"""Accept one workspace's frozen source evidence as its DataVersion package."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from threading import RLock
from typing import Protocol
from uuid import UUID, uuid5

from impodo.application.data_version.inspection import SourceFileCatalog
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    DataVersionSourcePackageService,
    SourcePackageCatalog,
    SourcePackageConfiguration,
    SourcePackageDataset,
    SourcePackageOrigin,
    SourcePackageState,
    WorkspaceSourceProjection,
    WorkspaceSourceProjectionService,
    source_column_contract_hash,
)
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.contracts import SourceConfiguration, SourceSelection
from impodo.domain.workspace.workbench import WorkspaceStateService

from ..domain.data_version.models import DataVersionState
from ..domain.odoo_provenance import OdooCaptureManifest
from ..domain.source_binding import require_file_source
from ..domain.source_snapshot import SourceSnapshot
from .data_version.service import DataVersionService
from .workspace.service import MigrationWorkspaceService


class FileSelectionFreezer(Protocol):
    """Freeze one file selection without reopening accepted source evidence."""

    def freeze_selection(
        self,
        workspace_id: str,
        *,
        dataset_names: Mapping[tuple[str, str], str],
        actor: Actor,
    ) -> SourceSelection: ...


class WorkspaceDataVersionSourceService:
    """Promote current source evidence once, then project references back."""

    def __init__(
        self,
        workspace_states: WorkspaceStateService,
        workspace_sources,
        data_versions: DataVersionService,
        migration_workspaces: MigrationWorkspaceService,
        packages: DataVersionSourcePackageService,
        projections: WorkspaceSourceProjectionService,
        source_workspace: FileSelectionFreezer,
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self.workspace_states = workspace_states
        self.workspace_sources = workspace_sources
        self.data_versions = data_versions
        self.migration_workspaces = migration_workspaces
        self.packages = packages
        self.projections = projections
        self.source_workspace = source_workspace
        self._run_local = local_operation or direct_local_operation
        self._file_selection_lock = RLock()

    def finalize_file_selection(
        self,
        workspace_id: str,
        *,
        dataset_names: Mapping[tuple[str, str], str],
        actor: Actor,
    ) -> WorkspaceSourceProjection:
        """Freeze and project one file selection exactly once.

        The lock covers the local cross-store boundary.  Retries after a
        completed freeze use only persisted selection/package metadata and do
        not publish snapshots or hash source files again.
        """

        with self._file_selection_lock:
            def existing_projection() -> WorkspaceSourceProjection | None:
                workspace = self.migration_workspaces.get(workspace_id, actor=actor)
                package = self.packages.repository.get_source_package(
                    workspace.data_version_id
                )
                if package is None or package.state is not SourcePackageState.FROZEN:
                    return None
                package.require_single_context_source()
                selection = self.workspace_sources.get_source_selection(workspace_id)
                if selection is None:
                    raise MigrationFoundationError(
                        "The frozen DataVersion source selection is missing"
                    )
                if not self._same_file_selection_request(selection, dataset_names):
                    raise MigrationFoundationError(
                        "This DataVersion source is already frozen; start a new "
                        "DataVersion to change its selected datasets"
                    )
                return self._materialize_projection(
                    workspace_id, selection, package, actor=actor,
                )

            projected = self._run_local(existing_projection)
            if projected is not None:
                return projected

            selection = self.source_workspace.freeze_selection(
                workspace_id,
                dataset_names=dataset_names,
                actor=actor,
            )
            return self.accept_file_selection(
                workspace_id,
                selection,
                actor=actor,
            )

    def accept_file_selection(
        self,
        workspace_id: str,
        selection: SourceSelection,
        *,
        actor: Actor,
    ) -> WorkspaceSourceProjection:
        """Freeze canonical package evidence without copying source artifacts."""

        return self._run_local(
            lambda: self._accept_file_selection(workspace_id, selection, actor=actor)
        )

    def _accept_file_selection(
        self,
        workspace_id: str,
        selection: SourceSelection,
        *,
        actor: Actor,
    ) -> WorkspaceSourceProjection:
        """Publish canonical metadata in one local phase after artifact work."""

        workspace = self.migration_workspaces.get(workspace_id, actor=actor)
        data_version = self.data_versions.get(workspace.data_version_id, actor=actor)
        if selection.data_version_id != workspace.data_version_id:
            raise MigrationFoundationError(
                "The frozen dataset selection belongs to another DataVersion"
            )
        current = self.packages.repository.get_source_package(
            data_version.data_version_id
        )
        if current is None:
            raise MigrationFoundationError("DataVersion source package is missing")
        current.require_single_context_source()
        if current.state is SourcePackageState.DRAFT:
            if data_version.state is not DataVersionState.DRAFT:
                raise MigrationFoundationError(
                    "Only a draft DataVersion can accept source evidence"
                )
            if current.origin is not SourcePackageOrigin.FILE:
                raise MigrationFoundationError(
                    "File evidence cannot be added to an Odoo DataVersion"
                )
            catalogs = self.workspace_sources.get_source_catalogs(workspace_id)
            configurations = self.workspace_sources.get_source_configurations(
                workspace_id
            )
            snapshots = {
                item.dataset_id: item
                for item in self.workspace_sources.get_current_source_snapshots(
                    workspace_id
                )
            }
            catalog_by_file = {item.file_id: item for item in catalogs}
            try:
                datasets = tuple(
                    self._dataset(
                        item,
                        snapshots[item.dataset_id],
                        catalog_by_file,
                    )
                    for item in selection.datasets
                )
            except KeyError as error:
                raise MigrationFoundationError(
                    "A frozen dataset snapshot is missing"
                ) from error
            if (
                tuple(self._catalog(item) for item in catalogs)
                != current.catalogs
                or tuple(
                    self._configuration(item) for item in configurations
                )
                != current.configurations
            ):
                raise MigrationFoundationError(
                    "The workspace source cache does not match its DataVersion package"
                )
            current = self.packages.replace_datasets(
                data_version.data_version_id,
                datasets,
                actor=actor,
                expected_package_revision=current.revision,
            )
            current = self.packages.freeze(
                data_version.data_version_id,
                actor=actor,
                expected_data_version_revision=data_version.optimistic_revision,
                expected_package_revision=current.revision,
                operation_id=self._operation(
                    selection.selection_id,
                    "accept-data-version-package",
                ),
            )
        return self._materialize_projection(
            workspace_id,
            selection,
            current,
            actor=actor,
        )

    def accept_odoo_capture(
        self,
        workspace_id: str,
        selection: SourceSelection,
        snapshots: SourceSnapshot | tuple[SourceSnapshot, ...],
        manifests: OdooCaptureManifest | tuple[OdooCaptureManifest, ...],
        *,
        actor: Actor,
    ) -> WorkspaceSourceProjection:
        """Freeze one complete Odoo capture set and expose only its references."""

        workspace = self.migration_workspaces.get(workspace_id, actor=actor)
        data_version = self.data_versions.get(workspace.data_version_id, actor=actor)
        snapshot_set = (
            tuple(snapshots) if isinstance(snapshots, tuple) else (snapshots,)
        )
        manifest_set = (
            tuple(manifests) if isinstance(manifests, tuple) else (manifests,)
        )
        snapshot_by_dataset = {item.dataset_id: item for item in snapshot_set}
        manifest_by_dataset = {item.dataset_id: item for item in manifest_set}
        dataset_by_id = {item.dataset_id: item for item in selection.datasets}
        if (
            selection.data_version_id != workspace.data_version_id
            or not dataset_by_id
            or len(dataset_by_id) != len(selection.datasets)
            or len(snapshot_by_dataset) != len(snapshot_set)
            or len(manifest_by_dataset) != len(manifest_set)
            or set(snapshot_by_dataset) != set(dataset_by_id)
            or set(manifest_by_dataset) != set(dataset_by_id)
            or any(
                item.data_version_id != workspace.data_version_id
                for item in (*snapshot_set, *manifest_set)
            )
        ):
            raise MigrationFoundationError(
                "The Odoo capture belongs to another DataVersion"
            )
        for dataset in selection.datasets:
            snapshot = snapshot_by_dataset[dataset.dataset_id]
            manifest = manifest_by_dataset[dataset.dataset_id]
            if (
                dataset.dataset_id != snapshot.dataset_id
                or dataset.name != snapshot.dataset_name
                or dataset.source != snapshot.source
                or dataset.row_count != snapshot.row_count
                or tuple(item.stable_key for item in dataset.columns)
                != tuple(item.stable_key for item in snapshot.schema.columns)
                or manifest.dataset_id != dataset.dataset_id
                or manifest.dataset_name != dataset.name
                or manifest.row_count != dataset.row_count
                or manifest.data_logical_hash != snapshot.data_logical_hash
                or manifest.data_sha256 != snapshot.parquet_sha256
                or manifest.data_storage_key != snapshot.parquet_storage_key
            ):
                raise MigrationFoundationError(
                    "The Odoo capture does not match its frozen dataset snapshot"
                )
        current = self.packages.repository.get_source_package(
            data_version.data_version_id
        )
        if current is None:
            raise MigrationFoundationError("DataVersion source package is missing")
        current.require_single_context_source()
        if current.state is SourcePackageState.DRAFT:
            if data_version.state is not DataVersionState.DRAFT:
                raise MigrationFoundationError(
                    "Only a draft DataVersion can accept source evidence"
                )
            if current.origin is not SourcePackageOrigin.ODOO:
                raise MigrationFoundationError(
                    "Odoo evidence cannot be added to a file DataVersion"
                )
            package = DataVersionSourcePackage(
                data_version_id=data_version.data_version_id,
                project_id=workspace.project_id,
                revision=current.revision + 1,
                origin=SourcePackageOrigin.ODOO,
                state=SourcePackageState.DRAFT,
                files=(),
                catalogs=(),
                configurations=(),
                datasets=tuple(
                    SourcePackageDataset(
                        dataset_id=dataset.dataset_id,
                        display_name=dataset.name,
                        source_file_ids=(),
                        source=dataset.source,
                        row_count=dataset.row_count,
                        columns=dataset.columns,
                        schema_hash=source_column_contract_hash(dataset.columns),
                        snapshot_hash=snapshot.logical_hash,
                        snapshot_storage_key=snapshot.parquet_storage_key,
                        manifest={
                            "capture_manifest_hash": manifest.content_hash,
                            "capture_manifest_id": manifest.manifest_id,
                            "data_logical_hash": snapshot.data_logical_hash,
                            "data_size_bytes": manifest.data_size_bytes,
                            "parquet_sha256": snapshot.parquet_sha256,
                            "physical_selection_hash": (
                                snapshot.physical_selection_hash
                            ),
                            "provenance_logical_hash": (
                                manifest.provenance_logical_hash
                            ),
                            "provenance_sha256": manifest.provenance_sha256,
                            "provenance_size_bytes": (
                                manifest.provenance_size_bytes
                            ),
                            "provenance_storage_key": (
                                manifest.provenance_storage_key
                            ),
                            "reader_contract_version": (
                                snapshot.reader_contract_version
                            ),
                        },
                    )
                    for dataset in selection.datasets
                    for snapshot in (snapshot_by_dataset[dataset.dataset_id],)
                    for manifest in (manifest_by_dataset[dataset.dataset_id],)
                ),
                updated_at=datetime.now(UTC),
            )
            current = self.packages.replace_draft(
                package,
                actor=actor,
                expected_package_revision=current.revision,
            )
            current = self.packages.freeze(
                data_version.data_version_id,
                actor=actor,
                expected_data_version_revision=data_version.optimistic_revision,
                expected_package_revision=current.revision,
                operation_id=self._operation(
                    selection.selection_id,
                    "accept-odoo-data-version-package",
                ),
            )
        return self._materialize_projection(
            workspace_id,
            selection,
            current,
            actor=actor,
        )

    def _materialize_projection(
        self,
        workspace_id: str,
        selection: SourceSelection,
        package: DataVersionSourcePackage,
        *,
        actor: Actor,
    ) -> WorkspaceSourceProjection:
        package.require_single_context_source()
        selected_ids = tuple(sorted(item.dataset_id for item in selection.datasets))
        packaged_ids = tuple(sorted(item.dataset_id for item in package.datasets))
        selected_datasets = tuple(
            sorted(selection.datasets, key=lambda item: item.dataset_id)
        )
        packaged_datasets = tuple(
            sorted(
                (item.to_mapping_dataset() for item in package.datasets),
                key=lambda item: item.dataset_id,
            )
        )
        if selected_ids != packaged_ids or selected_datasets != packaged_datasets:
            raise MigrationFoundationError(
                "The workspace selection does not match its frozen DataVersion"
            )
        physical_hashes = {
            str(item.manifest.get("physical_selection_hash", ""))
            for item in package.datasets
        }
        if physical_hashes != {selection.content_hash}:
            raise MigrationFoundationError(
                "The workspace source identity does not match its frozen DataVersion"
            )
        projected = self.projections.repository.get_workspace_source_projection(
            workspace_id
        )
        if projected is not None:
            if (
                projected.data_version_id != package.data_version_id
                or projected.package_hash != package.content_hash
                or tuple(item.dataset_id for item in projected.datasets)
                != packaged_ids
            ):
                raise MigrationFoundationError(
                    "The workspace source references do not match its DataVersion"
                )
            return projected
        workspace = self.migration_workspaces.get(workspace_id, actor=actor)
        return self.projections.materialize(
            workspace_id,
            actor=actor,
            dataset_ids=tuple(item.dataset_id for item in package.datasets),
            expected_workspace_revision=workspace.optimistic_revision,
            operation_id=self._operation(
                selection.selection_id,
                "project-workspace-source",
            ),
        )

    @staticmethod
    def _catalog(catalog: SourceFileCatalog) -> SourcePackageCatalog:
        return SourcePackageCatalog(
            file_id=catalog.file_id,
            source_sha256=(
                catalog.source_sha256
                if catalog.source_sha256.startswith("sha256:")
                else f"sha256:{catalog.source_sha256}"
            ),
            payload=json.loads(catalog.to_json()),
        )

    @staticmethod
    def _configuration(
        configuration: SourceConfiguration,
    ) -> SourcePackageConfiguration:
        return SourcePackageConfiguration(
            file_id=configuration.file_id,
            catalog_hash=configuration.catalog_hash,
            payload=json.loads(configuration.to_json()),
        )

    @staticmethod
    def _dataset(dataset, snapshot, catalogs) -> SourcePackageDataset:
        binding = require_file_source(dataset.source)
        if binding.file_id not in catalogs:
            raise MigrationFoundationError("Frozen dataset catalogue is missing")
        return SourcePackageDataset(
            dataset_id=dataset.dataset_id,
            display_name=dataset.name,
            source_file_ids=(binding.file_id,),
            source=dataset.source,
            row_count=dataset.row_count,
            columns=dataset.columns,
            schema_hash=source_column_contract_hash(dataset.columns),
            snapshot_hash=snapshot.logical_hash,
            snapshot_storage_key=snapshot.parquet_storage_key,
            manifest={
                "data_logical_hash": snapshot.data_logical_hash,
                "parquet_sha256": snapshot.parquet_sha256,
                "physical_selection_hash": snapshot.physical_selection_hash,
                "reader_contract_version": snapshot.reader_contract_version,
            },
        )

    @staticmethod
    def _operation(selection_id: str, name: str) -> str:
        return str(uuid5(UUID(selection_id), name))

    @staticmethod
    def _same_file_selection_request(
        selection: SourceSelection,
        dataset_names: Mapping[tuple[str, str], str],
    ) -> bool:
        requested = {
            (str(file_id), str(table_key)): str(name).strip()
            for (file_id, table_key), name in dataset_names.items()
        }
        try:
            selected = {
                (binding.file_id, binding.table_key): dataset.name
                for dataset in selection.datasets
                for binding in (require_file_source(dataset.source),)
            }
        except (TypeError, ValueError):
            return False
        return requested == selected
