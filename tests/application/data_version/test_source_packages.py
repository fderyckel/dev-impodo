"""Verify DataVersion ownership and workspace source projections."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import duckdb

from impodo.adapters.duckdb.derived_entity_repository import DerivedEntityRepository
from impodo.adapters.duckdb.foundation_source_package_reader import (
    read_source_package_store,
)
from impodo.adapters.duckdb.migration_foundation_database import (
    MigrationFoundationDatabase,
)
from impodo.adapters.duckdb.migration_foundation_repository import (
    MigrationFoundationRepository,
)
from impodo.adapters.duckdb.migration_workspace_engine_database import (
    FixedMigrationWorkspaceEngineDatabase,
)
from impodo.adapters.duckdb.odoo_database_binding_repository import (
    DuckDbOdooDatabaseBindingRepository,
)
from impodo.adapters.duckdb.projected_preparation_source_repository import (
    ProjectedPreparationSourceRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.schema.data_version_store import (
    DATA_VERSION_STORE_GENERATION,
)
from impodo.adapters.duckdb.schema.migration_registry import (
    MIGRATION_REGISTRY_GENERATION,
)
from impodo.adapters.duckdb.schema.migration_workspace_store import (
    MIGRATION_WORKSPACE_GENERATION,
)
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.adapters.protected_odoo_source_company_scope import (
    ProtectedOdooSourceCompanyScopeStore,
)
from impodo.adapters.protected_project_evidence_store import (
    ProtectedProjectEvidenceStore,
)
from impodo.application.data_version.odoo_company_scope import (
    DataVersionOdooCompanyScopeService,
)
from impodo.application.data_version.service import DataVersionService
from impodo.application.data_version.source_packages import (
    DataVersionSourceIntakeService,
    DataVersionSourcePackage,
    DataVersionSourcePackageService,
    SourcePackageCatalog,
    SourcePackageConfiguration,
    SourcePackageDataset,
    SourcePackageFile,
    SourcePackageOrigin,
    SourcePackageState,
    WorkspaceSourceProjectionService,
    source_column_contract_hash,
)
from impodo.application.odoo_database_binding_service import OdooDatabaseBindingService
from impodo.application.project.service import MigrationProjectService
from impodo.application.run.service import MigrationRunService
from impodo.application.shared.artifacts import StoredArtifact
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.application.workspace.preparation.job_models import PreparationWorkspace
from impodo.application.workspace.service import MigrationWorkspaceService
from impodo.application.workspace_source_projection import (
    WorkspaceMappingSourceProjection,
)
from impodo.domain.data_version.models import DataVersionState
from impodo.domain.odoo.company import OdooCompanySelection, odoo_company_context_hash
from impodo.domain.odoo.company_transfer import (
    OdooCompanyHierarchyEntry,
    OdooCompanyTransferAccess,
    OdooVerifiedCompanyChoice,
)
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
    OdooDatabaseGeneration,
    OdooDatabaseGenerationConflict,
    database_scope_hash,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    MigrationOperationState,
    MigrationStorageCompatibilityError,
    utc_now,
)
from impodo.domain.run.models import MigrationRunPurpose
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import (
    LOCAL_ACTOR,
    Actor,
    ActorIdentity,
    AuthorizationError,
    CapabilityAuthorizationPolicy,
)
from impodo.domain.shared.models import OdooReadIdentity, ProtectedOdooReadContext
from impodo.domain.source_binding import FileSourceBinding, OdooSourceBinding
from impodo.domain.workspace.contracts import SourceDatasetColumn
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.support.database_probe import count_duckdb_statements


class SimulatedCrash(RuntimeError):
    pass


class MemoryArtifactStore:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], bytes] = {}

    def store_source(
        self,
        project_id,
        *,
        artifact_id,
        suffix,
        stream,
        maximum_bytes,
        chunk_bytes,
        validator,
    ):
        del chunk_bytes, validator
        payload = stream.read(maximum_bytes + 1)
        if len(payload) > maximum_bytes:
            raise AssertionError("Test upload exceeded its declared bound")
        storage_key = f"inbox/{artifact_id}{suffix}"
        self.items[(project_id, storage_key)] = payload
        return StoredArtifact(
            storage_key=storage_key,
            size_bytes=len(payload),
            sha256=f"sha256:{sha256(payload).hexdigest()}",
        )

    def delete_source(self, project_id, storage_key) -> None:
        del self.items[(project_id, storage_key)]


def _crash_at(expected_stage: str):
    def crash(stage: str) -> None:
        if stage == expected_stage:
            raise SimulatedCrash(stage)

    return crash


class DataVersionSourcePackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.database = MigrationFoundationDatabase(self.root)
        self.repository = MigrationFoundationRepository(self.database)
        authorization = CapabilityAuthorizationPolicy()
        self.projects = MigrationProjectService(self.repository, authorization)
        self.data_versions = DataVersionService(self.repository, authorization)
        self.runs = MigrationRunService(self.repository, authorization)
        self.workspaces = MigrationWorkspaceService(
            self.repository,
            authorization,
        )
        self.sources = DataVersionSourcePackageService(
            self.repository,
            authorization,
        )
        self.projections = WorkspaceSourceProjectionService(
            self.repository,
            authorization,
        )
        self.project = self.projects.create(
            actor=LOCAL_ACTOR,
            display_name="Legacy ERP rollout",
            migration_purpose="Move governed master data to Odoo 19",
            source_system_identity="Fictional Legacy ERP",
        )
        self.data_version = self.data_versions.create(
            self.project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=self.project.optimistic_revision,
            purpose="AUTHORING",
            label="Representative source package",
        )

    def _package(self, *, revision: int = 1) -> DataVersionSourcePackage:
        received_at = utc_now()
        file_id = str(uuid4())
        file_hash = content_hash("fictional-source-bytes")
        catalog_payload = {
            "format": "CSV",
            "tables": ["Customers", "Products"],
        }
        catalog = SourcePackageCatalog(
            file_id=file_id,
            source_sha256=file_hash,
            payload=catalog_payload,
        )
        physical_selection_hash = content_hash("physical-selection")
        columns = (
            SourceDatasetColumn(
                ordinal=1,
                source_name="Legacy ID",
                stable_key="column:legacy_id",
                candidate_type="INTEGER",
            ),
            SourceDatasetColumn(
                ordinal=2,
                source_name="Name",
                stable_key="column:name",
                candidate_type="STRING",
            ),
        )
        return DataVersionSourcePackage(
            data_version_id=self.data_version.data_version_id,
            project_id=self.project.project_id,
            revision=revision,
            origin=SourcePackageOrigin.FILE,
            state=SourcePackageState.DRAFT,
            files=(
                SourcePackageFile(
                    file_id=file_id,
                    display_name="legacy-export.csv",
                    storage_key=f"source/{file_hash}/legacy-export.csv",
                    size_bytes=2_048,
                    sha256=file_hash,
                    received_at=received_at,
                ),
            ),
            catalogs=(catalog,),
            configurations=(
                SourcePackageConfiguration(
                    file_id=file_id,
                    catalog_hash=catalog.content_hash,
                    payload={
                        "encoding": "utf-8",
                        "selected_tables": ["Customers", "Products"],
                    },
                ),
            ),
            datasets=(
                SourcePackageDataset(
                    dataset_id="customers",
                    display_name="Customers",
                    source_file_ids=(file_id,),
                    source=FileSourceBinding(
                        file_id=file_id,
                        table_key="Customers",
                        source_sha256=file_hash,
                        catalog_hash=catalog.content_hash,
                        encoding="utf-8",
                        delimiter=",",
                        header_row=1,
                    ),
                    row_count=150,
                    columns=columns,
                    schema_hash=source_column_contract_hash(columns),
                    snapshot_hash=content_hash("customer-snapshot"),
                    snapshot_storage_key="snapshots/customers.parquet",
                    manifest={
                        "logical_name": "customers",
                        "physical_selection_hash": physical_selection_hash,
                    },
                ),
                SourcePackageDataset(
                    dataset_id="products",
                    display_name="Products",
                    source_file_ids=(file_id,),
                    source=FileSourceBinding(
                        file_id=file_id,
                        table_key="Products",
                        source_sha256=file_hash,
                        catalog_hash=catalog.content_hash,
                        encoding="utf-8",
                        delimiter=",",
                        header_row=1,
                    ),
                    row_count=75,
                    columns=columns,
                    schema_hash=source_column_contract_hash(columns),
                    snapshot_hash=content_hash("product-snapshot"),
                    snapshot_storage_key="snapshots/products.parquet",
                    manifest={
                        "logical_name": "products",
                        "physical_selection_hash": physical_selection_hash,
                    },
                ),
            ),
            updated_at=received_at,
        )

    def _freeze(self, *, fault=None, operation_id: str | None = None):
        if self.sources.repository.get_source_package(
            self.data_version.data_version_id
        ) is None:
            self.sources.replace_draft(
                self._package(),
                actor=LOCAL_ACTOR,
                expected_package_revision=None,
            )
        return self.sources.freeze(
            self.data_version.data_version_id,
            actor=LOCAL_ACTOR,
            expected_data_version_revision=self.data_version.optimistic_revision,
            expected_package_revision=1,
            operation_id=operation_id or str(uuid4()),
            fault=fault,
        )

    def _odoo_package(self) -> DataVersionSourcePackage:
        now = utc_now()
        evidence_hash = content_hash("odoo-source-evidence")
        columns = (
            SourceDatasetColumn(
                ordinal=1,
                source_name="Name",
                stable_key="column:name",
                candidate_type="STRING",
            ),
        )
        return DataVersionSourcePackage(
            data_version_id=self.data_version.data_version_id,
            project_id=self.project.project_id,
            revision=1,
            origin=SourcePackageOrigin.ODOO,
            state=SourcePackageState.DRAFT,
            files=(),
            catalogs=(),
            configurations=(),
            datasets=(
                SourcePackageDataset(
                    dataset_id="partners",
                    display_name="Contacts",
                    source_file_ids=(),
                    source=OdooSourceBinding(
                        capture_selection_hash=evidence_hash,
                        model="res.partner",
                        policy_hash=content_hash("source-policy"),
                        connection_target_hash=content_hash("source-target"),
                        schema_scope_hash=content_hash("source-schema"),
                        read_principal_hash=content_hash("source-principal"),
                        read_permission_hash=content_hash("source-permission"),
                        context_hash=content_hash("source-context"),
                    ),
                    row_count=20,
                    columns=columns,
                    schema_hash=source_column_contract_hash(columns),
                    snapshot_hash=content_hash("partner-snapshot"),
                    snapshot_storage_key="snapshots/partners.parquet",
                    manifest={"model": "res.partner"},
                ),
            ),
            updated_at=now,
        )

    def _run_and_workspaces(self):
        project = self.projects.get(self.project.project_id, actor=LOCAL_ACTOR)
        run = self.runs.create(
            project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=project.optimistic_revision,
            data_version_id=self.data_version.data_version_id,
            purpose="AUTHORING",
            label="Authoring run",
        )
        project = self.projects.get(project.project_id, actor=LOCAL_ACTOR)
        customer = self.workspaces.create(
            project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=project.optimistic_revision,
            data_version_id=self.data_version.data_version_id,
            migration_run_id=run.migration_run_id,
            display_name="Customer workspace",
        )
        project = self.projects.get(project.project_id, actor=LOCAL_ACTOR)
        product = self.workspaces.create(
            project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=project.optimistic_revision,
            data_version_id=self.data_version.data_version_id,
            migration_run_id=run.migration_run_id,
            display_name="Product workspace",
        )
        return customer, product

    def test_exact_generations_store_source_only_in_data_version(self) -> None:
        candidate = self._package()
        reordered = replace(candidate, datasets=tuple(reversed(candidate.datasets)))
        self.assertEqual(reordered.content_hash, candidate.content_hash)
        self.assertEqual(
            tuple(item.dataset_id for item in reordered.datasets),
            ("customers", "products"),
        )
        package = self.sources.replace_draft(
            reordered,
            actor=LOCAL_ACTOR,
            expected_package_revision=None,
        )
        self.assertEqual(package.revision, 1)
        data_path = self.database.data_version_store_path(
            self.project.project_id,
            self.data_version.data_version_id,
        )
        with self.database.connect(self.database.registry_path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT generation FROM schema_version"
                ).fetchone(),
                (MIGRATION_REGISTRY_GENERATION,),
            )
            self.assertIn("expected_revision", {
                str(row[1])
                for row in connection.execute(
                    "PRAGMA table_info('project_operation_intent')"
                ).fetchall()
            })
        with self.database.connect(data_path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT generation FROM schema_version"
                ).fetchone(),
                (DATA_VERSION_STORE_GENERATION,),
            )
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM source_package_file"
                ).fetchone(),
                (1,),
            )
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM source_package_dataset"
                ).fetchone(),
                (2,),
            )

    def test_file_intake_builds_one_draft_before_acceptance(self) -> None:
        artifacts = MemoryArtifactStore()
        intake = DataVersionSourceIntakeService(
            self.repository,
            CapabilityAuthorizationPolicy(),
            artifacts,
        )
        draft = intake.accept(
            self.data_version.data_version_id,
            actor=LOCAL_ACTOR,
            expected_package_revision=None,
            display_name="customers.csv",
            stream=BytesIO(b"legacy_id,name\n1,Ada\n"),
        )
        self.assertEqual(draft.revision, 1)
        self.assertEqual(draft.catalogs, ())
        with self.assertRaises(MigrationFoundationError):
            self.sources.freeze(
                self.data_version.data_version_id,
                actor=LOCAL_ACTOR,
                expected_data_version_revision=(
                    self.data_version.optimistic_revision
                ),
                expected_package_revision=draft.revision,
                operation_id=str(uuid4()),
            )
        source_file = draft.files[0]
        catalog = SourcePackageCatalog(
            file_id=source_file.file_id,
            source_sha256=source_file.sha256,
            payload={"format": "CSV", "tables": ["Customers"]},
        )
        draft = self.sources.record_catalog(
            draft.data_version_id,
            catalog,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        draft = self.sources.confirm_configuration(
            draft.data_version_id,
            SourcePackageConfiguration(
                file_id=source_file.file_id,
                catalog_hash=catalog.content_hash,
                payload={"encoding": "utf-8", "selected_tables": ["Customers"]},
            ),
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        columns = (
            SourceDatasetColumn(
                ordinal=1,
                source_name="Legacy ID",
                stable_key="column:legacy_id",
                candidate_type="INTEGER",
            ),
        )
        draft = self.sources.replace_datasets(
            draft.data_version_id,
            (
                SourcePackageDataset(
                    dataset_id="customers",
                    display_name="Customers",
                    source_file_ids=(source_file.file_id,),
                    source=FileSourceBinding(
                        file_id=source_file.file_id,
                        table_key="Customers",
                        source_sha256=source_file.sha256,
                        catalog_hash=catalog.content_hash,
                        encoding="utf-8",
                        delimiter=",",
                        header_row=1,
                    ),
                    row_count=1,
                    columns=columns,
                    schema_hash=source_column_contract_hash(columns),
                    snapshot_hash=content_hash("customer-snapshot"),
                    snapshot_storage_key="snapshots/customers.parquet",
                    manifest={"logical_name": "customers"},
                ),
            ),
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        frozen = self.sources.freeze(
            draft.data_version_id,
            actor=LOCAL_ACTOR,
            expected_data_version_revision=self.data_version.optimistic_revision,
            expected_package_revision=draft.revision,
            operation_id=str(uuid4()),
        )
        self.assertEqual(frozen.state, SourcePackageState.FROZEN)
        self.assertIn(
            (draft.data_version_id, source_file.storage_key),
            artifacts.items,
        )

    def test_two_workspaces_reference_different_datasets_without_copying(self) -> None:
        frozen = self._freeze()
        customer, product = self._run_and_workspaces()
        customer_projection = self.projections.materialize(
            customer.workspace_id,
            actor=LOCAL_ACTOR,
            dataset_ids=("customers",),
            expected_workspace_revision=customer.optimistic_revision,
            operation_id=str(uuid4()),
        )
        product_projection = self.projections.materialize(
            product.workspace_id,
            actor=LOCAL_ACTOR,
            dataset_ids=("products",),
            expected_workspace_revision=product.optimistic_revision,
            operation_id=str(uuid4()),
        )
        self.assertEqual(customer_projection.package_hash, frozen.content_hash)
        self.assertEqual(product_projection.package_hash, frozen.content_hash)
        self.assertEqual(
            tuple(item.dataset_id for item in customer_projection.datasets),
            ("customers",),
        )
        self.assertEqual(
            tuple(item.dataset_id for item in product_projection.datasets),
            ("products",),
        )
        mapping_sources = WorkspaceMappingSourceProjection(self.repository)
        customer_selection = mapping_sources.get_mapping_source_selection(
            customer.workspace_id
        )
        product_selection = mapping_sources.get_mapping_source_selection(
            product.workspace_id
        )
        customer_physical = mapping_sources.get_source_selection(
            customer.workspace_id
        )
        assert customer_selection is not None
        assert product_selection is not None
        assert customer_physical is not None
        self.assertEqual(
            tuple(item.dataset_id for item in customer_selection.datasets),
            ("customers",),
        )
        self.assertEqual(
            tuple(item.dataset_id for item in product_selection.datasets),
            ("products",),
        )
        self.assertNotEqual(
            customer_selection.content_hash,
            product_selection.content_hash,
        )
        self.assertEqual(
            customer_physical.content_hash,
            content_hash("physical-selection"),
        )
        for workspace in (customer, product):
            path = self.database.workspace_store_path(
                workspace.project_id,
                workspace.workspace_id,
            )
            with self.database.connect(path) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT generation FROM schema_version"
                    ).fetchone(),
                    (MIGRATION_WORKSPACE_GENERATION,),
                )
                tables = {
                    str(row[0])
                    for row in connection.execute("SHOW TABLES").fetchall()
                }
                self.assertNotIn("source_package_file", tables)
                self.assertNotIn("source_package_catalog", tables)
                self.assertNotIn("source_snapshot_manifest", tables)
        data_path = self.database.data_version_store_path(
            self.project.project_id,
            self.data_version.data_version_id,
        )
        self.assertEqual(
            list(self.root.rglob("data-version.duckdb")),
            [data_path],
        )

    def test_preparation_worker_reads_projected_selection_from_data_version(self) -> None:
        frozen = self._freeze()
        customer, _product = self._run_and_workspaces()
        projection = self.projections.materialize(
            customer.workspace_id,
            actor=LOCAL_ACTOR,
            dataset_ids=("customers",),
            expected_workspace_revision=customer.optimistic_revision,
            operation_id=str(uuid4()),
        )
        accepted = self.data_versions.get(
            self.data_version.data_version_id,
            actor=LOCAL_ACTOR,
        )
        packet = PreparationWorkspace(
            project_id=customer.project_id,
            data_version_id=customer.data_version_id,
            data_version_number=accepted.version_number,
            data_version_purpose=accepted.purpose,
            migration_run_id=customer.migration_run_id,
            migration_run_purpose=MigrationRunPurpose.AUTHORING,
            workspace_id=customer.workspace_id,
            source_package_hash=projection.package_hash,
            source_dataset_ids=("customers",),
        )
        database = FixedMigrationWorkspaceEngineDatabase(
            self.root,
            project_id=packet.project_id,
            workspace_id=packet.workspace_id,
            data_version_id=packet.data_version_id,
            migration_run_id=packet.migration_run_id,
            recipe_application_id=None,
        )
        repository = ProjectedPreparationSourceRepository(
            database,
            DerivedEntityRepository(database),
            packet,
        )

        selection = repository.get_source_selection(customer.workspace_id)

        self.assertIsNotNone(selection)
        assert selection is not None
        self.assertEqual(selection.data_version_id, frozen.data_version_id)
        self.assertEqual(selection.content_hash, content_hash("physical-selection"))
        self.assertEqual(
            tuple(item.dataset_id for item in selection.datasets),
            ("customers",),
        )

    def test_freeze_is_immutable_and_updates_data_version_identity(self) -> None:
        frozen = self._freeze()
        self.assertEqual(frozen.state, SourcePackageState.FROZEN)
        data_version = self.data_versions.get(
            self.data_version.data_version_id,
            actor=LOCAL_ACTOR,
        )
        self.assertEqual(data_version.state, DataVersionState.FROZEN)
        self.assertEqual(data_version.source_package_hash, frozen.content_hash)
        with self.assertRaises(MigrationConflictError):
            self.repository.replace_draft_source_package(
                replace(
                    frozen,
                    revision=frozen.revision + 1,
                    state=SourcePackageState.DRAFT,
                    frozen_at=None,
                ),
                expected_package_revision=frozen.revision,
                actor=LOCAL_ACTOR,
            )

    def test_each_frozen_package_read_computes_one_complete_digest(self) -> None:
        frozen = self._freeze()
        expected_digest = frozen.content_hash
        package_digests = []

        def observe_hash(payload: object) -> str:
            digest = content_hash(payload)
            if digest == expected_digest:
                package_digests.append(digest)
            return digest

        with patch(
            "impodo.application.data_version.source_packages.content_hash", observe_hash,
        ):
            for _ in range(2):
                package_digests.clear()
                saved = self.repository.get_source_package(frozen.data_version_id)
                self.assertEqual(saved, frozen)
                self.assertEqual(package_digests, [expected_digest])

    def test_frozen_package_read_rejects_each_stored_digest_and_changed_contents(self) -> None:
        frozen = self._freeze()
        path = self.database.data_version_store_path(frozen.project_id, frozen.data_version_id)
        wrong_digest = "sha256:" + "0" * 64
        for update, value in (
            ("UPDATE source_package_state SET package_hash = ?", wrong_digest),
            ("UPDATE data_version_identity SET source_package_hash = ?", wrong_digest),
            (
                "UPDATE source_package_dataset SET display_name = ? WHERE dataset_id = 'customers'",
                "Archived customers",
            ),
        ):
            with self.subTest(update=update), self.database.connect(path) as connection:
                connection.begin()
                connection.execute(update, [value])
                with self.assertRaisesRegex(
                    MigrationConflictError, "Stored source package hash is inconsistent",
                ):
                    read_source_package_store(
                        connection,
                        expected_data_version_id=frozen.data_version_id,
                        expected_project_id=frozen.project_id,
                    )
                connection.rollback()

    def test_odoo_package_uses_the_same_data_version_boundary(self) -> None:
        saved = self.sources.replace_draft(
            self._odoo_package(),
            actor=LOCAL_ACTOR,
            expected_package_revision=None,
        )
        self.assertEqual(saved.origin, SourcePackageOrigin.ODOO)
        self.assertEqual(saved.files, ())
        frozen = self.sources.freeze(
            self.data_version.data_version_id,
            actor=LOCAL_ACTOR,
            expected_data_version_revision=self.data_version.optimistic_revision,
            expected_package_revision=saved.revision,
            operation_id=str(uuid4()),
        )
        self.assertEqual(frozen.state, SourcePackageState.FROZEN)
        self.assertEqual(
            tuple(item.dataset_id for item in frozen.datasets),
            ("partners",),
        )

    def _company_choice(self, ids=(17, 29), *, major=20):
        target = content_hash("fictional-target")
        companies = (
            OdooCompanyHierarchyEntry(OdooCompanySelection(target, 17, "Fictional North"), None, 17),
            OdooCompanyHierarchyEntry(OdooCompanySelection(target, 29, "Fictional South"), None, 29),
            OdooCompanyHierarchyEntry(OdooCompanySelection(target, 43, "Fictional North Branch"), 17, 17),
        )

        def evidence(ordered):
            identity = OdooReadIdentity(
                target, content_hash("fictional-principal"), content_hash("fictional-permissions"),
                odoo_company_context_hash(ordered[0], ordered), ("res.company",), utc_now().isoformat(),
            )
            return OdooCompanyTransferAccess(
                major, identity, ProtectedOdooReadContext(ordered[0], ordered),
                tuple(item for item in companies if item.company.company_id in ordered),
            )

        discovery = evidence((17, 29, 43))
        return OdooVerifiedCompanyChoice(
            database_scope_hash("https://odoo.example.test", "fictional"),
            discovery, evidence(discovery.choose_company_context(ids)),
        )

    def _company_scope_service(self, choice):
        workspace, other = self._run_and_workspaces()
        authorization = CapabilityAuthorizationPolicy()
        access = WorkspaceAccessService(self.repository, authorization)
        ledger = DuckDbOdooDatabaseBindingRepository(self.database)
        bindings = OdooDatabaseBindingService(
            access, authorization, ledger, review_admission=lambda *_: None,
        )
        generation = ledger.current("fictional-organization", choice.database_scope_hash)
        binding = ledger.bind(
            OdooDatabaseBinding(
                workspace.workspace_id, self.project.project_id, generation.organization_id,
                OdooDatabaseBindingRole.SOURCE, generation.scope_hash, generation.generation_hash,
                LOCAL_ACTOR.identity, utc_now(), str(uuid4()),
            ),
            expected_generation_hash=generation.generation_hash,
        )
        protected = ProtectedOdooSourceCompanyScopeStore(
            ProtectedProjectEvidenceStore(self.root, MemorySecretStore()),
        )
        service = DataVersionOdooCompanyScopeService(
            self.sources, access, bindings, protected, local_operation=run_local_operation_sync,
        )
        return service, binding, other, ledger, generation

    def test_company_choice_is_owned_by_draft_data_version_and_protected(self):
        initial = self.sources.replace_draft(
            self._odoo_package(), actor=LOCAL_ACTOR, expected_package_revision=None,
        )
        choice = self._company_choice()
        service, binding, other, _, _ = self._company_scope_service(choice)
        with count_duckdb_statements() as statements, collect_duckdb_request_timings() as timings:
            first = service.save(binding, choice, actor=LOCAL_ACTOR, expected_package_revision=1)
        self.assertLessEqual(timings.connection_count, 4)
        self.assertLessEqual(timings.schema_check_count, 4)
        self.assertLessEqual(len(statements), 65)
        self.assertEqual(first.revision, 2)
        self.assertEqual(first.datasets, ())
        self.assertEqual(
            service.save(binding, choice, actor=LOCAL_ACTOR, expected_package_revision=2), first,
        )
        self.assertNotEqual(first.content_hash, initial.content_hash)
        self.assertIsNotNone(first.odoo_company_scope)
        scope = service.read(other.workspace_id, actor=LOCAL_ACTOR)
        self.assertIsNotNone(scope)
        self.assertEqual(scope.choice, choice)
        self.assertEqual(scope.generation_hash, binding.generation_hash)
        self.assertEqual(scope.data_version_id, self.data_version.data_version_id)
        self.assertEqual(self.repository.get_source_package(self.data_version.data_version_id), first)
        # The stored package pointer and routine event contain no company names or IDs.
        path = self.database.data_version_store_path(self.project.project_id, self.data_version.data_version_id)
        with self.database.connect(path) as connection:
            reference_json = connection.execute(
                "SELECT odoo_company_scope_json FROM source_package_state"
            ).fetchone()[0]
            self.assertEqual(set(json.loads(reference_json)), {"logical_hash", "artifact_hash"})
            for detail, in connection.execute("SELECT detail_json FROM source_package_event").fetchall():
                self.assertNotIn("Fictional North", detail)
                self.assertNotIn("allowed_company_ids", detail)
        artifact, = tuple((self.root / ".project-evidence-protected").rglob("*.ipe"))
        self.assertNotIn(b"Fictional North", artifact.read_bytes())
        self.assertNotIn(b"allowed_company_ids", artifact.read_bytes())

        next_choice = self._company_choice((43, 29))
        with self.assertRaisesRegex(MigrationConflictError, "changed"):
            service.save(binding, next_choice, actor=LOCAL_ACTOR, expected_package_revision=1)
        second = service.save(binding, next_choice, actor=LOCAL_ACTOR, expected_package_revision=2)
        self.assertEqual(second.revision, 3)
        self.assertNotEqual(second.content_hash, first.content_hash)
        self.assertEqual(
            service.read(other.workspace_id, actor=LOCAL_ACTOR).choice.selected.context.allowed_company_ids,
            (29, 43),
        )
        with self.assertRaisesRegex(MigrationFoundationError, "multi-company capture"):
            self.sources.replace_draft(
                replace(initial, revision=4), actor=LOCAL_ACTOR, expected_package_revision=3,
            )
        with self.assertRaisesRegex(MigrationFoundationError, "multi-company capture"):
            self.sources.replace_datasets(
                self.data_version.data_version_id, initial.datasets,
                actor=LOCAL_ACTOR, expected_package_revision=3,
            )
        with self.assertRaisesRegex(MigrationFoundationError, "multi-company capture"):
            self.sources.freeze(
                self.data_version.data_version_id, actor=LOCAL_ACTOR,
                expected_data_version_revision=self.data_version.optimistic_revision,
                expected_package_revision=3, operation_id=str(uuid4()),
            )
        self.assertEqual(self.repository.get_source_package(self.data_version.data_version_id), second)
        self.assertEqual(self.data_versions.get(self.data_version.data_version_id, actor=LOCAL_ACTOR).state,
                         DataVersionState.DRAFT)
        # Removing the old immutable protected artifact does not change the new choice.
        artifact.unlink()
        self.assertEqual(service.read(other.workspace_id, actor=LOCAL_ACTOR).choice, next_choice)
        latest, = tuple((self.root / ".project-evidence-protected").rglob("*.ipe"))
        latest.write_bytes(b"tampered")
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable or changed"):
            service.read(other.workspace_id, actor=LOCAL_ACTOR)

    def test_company_choice_rejects_denied_actor_wrong_scope_stale_generation_and_frozen_package(self):
        initial = self.sources.replace_draft(
            self._odoo_package(), actor=LOCAL_ACTOR, expected_package_revision=None,
        )
        choice = self._company_choice(major=19)
        service, binding, other, ledger, generation = self._company_scope_service(choice)
        denied = replace(LOCAL_ACTOR, capabilities=frozenset())
        with self.assertRaises(AuthorizationError):
            service.save(binding, choice, actor=denied, expected_package_revision=1)
        with self.assertRaises(AuthorizationError):
            service.read(other.workspace_id, actor=denied)
        with self.assertRaisesRegex(MigrationFoundationError, "another Odoo source"):
            service.save(
                binding, replace(choice, database_scope_hash=content_hash("another-db")),
                actor=LOCAL_ACTOR, expected_package_revision=1,
            )
        with self.assertRaisesRegex(MigrationFoundationError, "another Odoo source"):
            service.save(replace(binding, role=OdooDatabaseBindingRole.DESTINATION), choice,
                         actor=LOCAL_ACTOR, expected_package_revision=1)
        self.assertEqual(self.repository.get_source_package(self.data_version.data_version_id), initial)
        self.sources.freeze(
            self.data_version.data_version_id, actor=LOCAL_ACTOR,
            expected_data_version_revision=self.data_version.optimistic_revision,
            expected_package_revision=1, operation_id=str(uuid4()),
        )
        with self.assertRaisesRegex(MigrationFoundationError, "draft Odoo DataVersion"):
            service.save(binding, choice, actor=LOCAL_ACTOR, expected_package_revision=1)
        ledger.declare(
            OdooDatabaseGeneration(
                generation.organization_id, generation.scope_hash, 1, generation.generation_hash,
                str(uuid4()), LOCAL_ACTOR.identity, utc_now(), "Fictional database reset",
            ),
            expected_generation_hash=generation.generation_hash,
        )
        with self.assertRaises(OdooDatabaseGenerationConflict):
            service.save(binding, choice, actor=LOCAL_ACTOR, expected_package_revision=1)

    def test_changed_company_scope_reference_fails_package_hash_verification(self):
        self.sources.replace_draft(
            self._odoo_package(), actor=LOCAL_ACTOR, expected_package_revision=None,
        )
        choice = self._company_choice()
        service, binding, _, _, _ = self._company_scope_service(choice)
        saved = service.save(binding, choice, actor=LOCAL_ACTOR, expected_package_revision=1)
        changed = replace(saved.odoo_company_scope, logical_hash=content_hash("other-scope"))
        path = self.database.data_version_store_path(self.project.project_id, self.data_version.data_version_id)
        with self.database.connect(path) as connection:
            connection.execute(
                "UPDATE source_package_state SET odoo_company_scope_json = ?",
                [json.dumps(changed.to_dict())],
            )
        with self.assertRaisesRegex(MigrationConflictError, "hash is inconsistent"):
            self.repository.get_source_package(self.data_version.data_version_id)

    def test_company_scope_publication_rechecks_revision_after_artifact_write(self):
        initial = self.sources.replace_draft(
            self._odoo_package(), actor=LOCAL_ACTOR, expected_package_revision=None,
        )
        choice = self._company_choice()
        service, binding, other, _, _ = self._company_scope_service(choice)
        original_put = service.protected.put

        def concurrent_edit(scope):
            reference = original_put(scope)
            self.sources.replace_draft(
                replace(initial, revision=2), actor=LOCAL_ACTOR,
                expected_package_revision=1,
            )
            return reference

        with patch.object(service.protected, "put", side_effect=concurrent_edit):
            with self.assertRaisesRegex(MigrationConflictError, "changed"):
                service.save(binding, choice, actor=LOCAL_ACTOR, expected_package_revision=1)
        unchanged = self.repository.get_source_package(self.data_version.data_version_id)
        self.assertIsNone(unchanged.odoo_company_scope)
        self.assertEqual(unchanged.datasets, initial.datasets)
        self.assertIsNone(service.read(other.workspace_id, actor=LOCAL_ACTOR))
        recovered = service.save(binding, choice, actor=LOCAL_ACTOR, expected_package_revision=2)
        self.assertEqual(recovered.revision, 3)
        self.assertEqual(service.read(other.workspace_id, actor=LOCAL_ACTOR).choice, choice)

    def test_company_scope_rejects_file_delivery_without_mutating_evidence(self):
        initial = self.sources.replace_draft(
            self._package(), actor=LOCAL_ACTOR, expected_package_revision=None,
        )
        choice = self._company_choice()
        service, binding, _, _, _ = self._company_scope_service(choice)
        with self.assertRaisesRegex(MigrationFoundationError, "draft Odoo DataVersion"):
            service.save(binding, choice, actor=LOCAL_ACTOR, expected_package_revision=1)
        self.assertEqual(self.repository.get_source_package(self.data_version.data_version_id), initial)
        self.assertEqual(tuple((self.root / ".project-evidence-protected").rglob("*.ipe")), ())

    def test_existing_frozen_package_upgrades_without_changing_hash(self):
        previous = self.sources.replace_draft(
            self._odoo_package(), actor=LOCAL_ACTOR, expected_package_revision=None,
        )
        frozen = self.sources.freeze(
            self.data_version.data_version_id, actor=LOCAL_ACTOR,
            expected_data_version_revision=self.data_version.optimistic_revision,
            expected_package_revision=previous.revision, operation_id=str(uuid4()),
        )
        path = self.database.data_version_store_path(self.project.project_id, self.data_version.data_version_id)
        with self.database.connect(path) as connection:
            connection.execute("ALTER TABLE source_package_state DROP COLUMN odoo_company_scope_json")
            connection.execute("UPDATE schema_version SET version = 1")
        reopened = self.repository.get_source_package(self.data_version.data_version_id)
        self.assertEqual(reopened, frozen)
        self.assertEqual(reopened.content_hash, content_hash({
            "catalogs": [item.to_dict() for item in frozen.catalogs],
            "configurations": [item.to_dict() for item in frozen.configurations],
            "data_version_id": frozen.data_version_id,
            "datasets": [item.to_dict() for item in frozen.datasets],
            "files": [item.to_dict() for item in frozen.files],
            "origin": frozen.origin.value,
            "project_id": frozen.project_id,
        }))
        with self.database.connect(path) as connection:
            self.assertEqual(connection.execute("SELECT version FROM schema_version").fetchone(), (2,))
            self.assertEqual(connection.execute("SELECT * FROM schema_migration").fetchall(),
                             [(1, 2, "odoo-source-company-scope-v2")])
            self.assertEqual(
                connection.execute("SELECT odoo_company_scope_json FROM source_package_state").fetchone(), (None,)
            )

    def test_projection_rejects_unknown_dataset_without_mutation(self) -> None:
        self._freeze()
        workspace, _ = self._run_and_workspaces()
        with self.assertRaises(MigrationConflictError):
            self.projections.materialize(
                workspace.workspace_id,
                actor=LOCAL_ACTOR,
                dataset_ids=("unknown",),
                expected_workspace_revision=workspace.optimistic_revision,
                operation_id=str(uuid4()),
            )
        self.assertIsNone(
            self.repository.get_workspace_source_projection(
                workspace.workspace_id
            )
        )

    def test_authorization_rejects_package_and_projection_mutation(self) -> None:
        denied = Actor(
            identity=ActorIdentity(
                issuer="impodo.test",
                subject_id="denied",
                display_name="Denied actor",
            ),
            capabilities=frozenset(),
        )
        with self.assertRaises(AuthorizationError):
            self.sources.replace_draft(
                self._package(),
                actor=denied,
                expected_package_revision=None,
            )
        artifacts = MemoryArtifactStore()
        intake = DataVersionSourceIntakeService(
            self.repository,
            CapabilityAuthorizationPolicy(),
            artifacts,
        )
        with self.assertRaises(AuthorizationError):
            intake.accept(
                self.data_version.data_version_id,
                actor=denied,
                expected_package_revision=None,
                display_name="customers.csv",
                stream=BytesIO(b"id,name\n1,Ada\n"),
            )
        self.assertEqual(artifacts.items, {})
        self._freeze()
        workspace, _ = self._run_and_workspaces()
        with self.assertRaises(AuthorizationError):
            self.projections.materialize(
                workspace.workspace_id,
                actor=denied,
                dataset_ids=("customers",),
                expected_workspace_revision=workspace.optimistic_revision,
                operation_id=str(uuid4()),
            )

    def test_package_and_projection_use_optimistic_revisions(self) -> None:
        package = self.sources.replace_draft(
            self._package(),
            actor=LOCAL_ACTOR,
            expected_package_revision=None,
        )
        with self.assertRaises(MigrationConflictError):
            self.sources.replace_draft(
                replace(package, revision=2, updated_at=utc_now()),
                actor=LOCAL_ACTOR,
                expected_package_revision=None,
            )
        self._freeze()
        workspace, _ = self._run_and_workspaces()
        projection = self.projections.materialize(
            workspace.workspace_id,
            actor=LOCAL_ACTOR,
            dataset_ids=("customers",),
            expected_workspace_revision=workspace.optimistic_revision,
            operation_id=str(uuid4()),
        )
        self.assertEqual(projection.workspace_id, workspace.workspace_id)
        with self.assertRaises(MigrationConflictError):
            self.projections.materialize(
                workspace.workspace_id,
                actor=LOCAL_ACTOR,
                dataset_ids=("products",),
                expected_workspace_revision=workspace.optimistic_revision,
                operation_id=str(uuid4()),
            )

    def test_freeze_and_projection_recover_after_cross_store_faults(self) -> None:
        self.sources.replace_draft(
            self._package(),
            actor=LOCAL_ACTOR,
            expected_package_revision=None,
        )
        freeze_operation = str(uuid4())
        with self.assertRaises(SimulatedCrash):
            self._freeze(
                operation_id=freeze_operation,
                fault=_crash_at("STORE_CREATED"),
            )
        self.assertEqual(
            self.repository.get_operation_intent(freeze_operation).state,
            MigrationOperationState.PENDING,
        )
        frozen = self._freeze(operation_id=freeze_operation)
        self.assertEqual(frozen.state, SourcePackageState.FROZEN)

        workspace, _ = self._run_and_workspaces()
        projection_operation = str(uuid4())
        with self.assertRaises(SimulatedCrash):
            self.projections.materialize(
                workspace.workspace_id,
                actor=LOCAL_ACTOR,
                dataset_ids=("customers",),
                expected_workspace_revision=workspace.optimistic_revision,
                operation_id=projection_operation,
                fault=_crash_at("STORE_CREATED"),
            )
        projection = self.projections.materialize(
            workspace.workspace_id,
            actor=LOCAL_ACTOR,
            dataset_ids=("customers",),
            expected_workspace_revision=workspace.optimistic_revision,
            operation_id=projection_operation,
        )
        self.assertEqual(
            tuple(item.dataset_id for item in projection.datasets),
            ("customers",),
        )
        path = self.database.workspace_store_path(
            workspace.project_id,
            workspace.workspace_id,
        )
        with self.database.connect(path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM workspace_source_projection"
                ).fetchone(),
                (1,),
            )

    def test_retired_foundation_storage_is_rejected_instead_of_upgraded(self) -> None:
        retired_root = self.root / "retired-foundation"
        retired_root.mkdir()
        registry = retired_root / "registry.duckdb"
        with duckdb.connect(str(registry)) as connection:
            connection.execute(
                "CREATE TABLE schema_version "
                "(singleton_id INTEGER, generation VARCHAR, version INTEGER)"
            )
            connection.execute(
                "INSERT INTO schema_version VALUES "
                "(1, 'impodo-migration-registry-retired-generation', 1)"
            )
        with self.assertRaises(MigrationStorageCompatibilityError):
            MigrationFoundationDatabase(retired_root)
        with duckdb.connect(str(registry), read_only=True) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT generation FROM schema_version"
                ).fetchone(),
                ("impodo-migration-registry-retired-generation",),
            )


if __name__ == "__main__":
    unittest.main()
