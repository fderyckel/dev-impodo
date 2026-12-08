"""Review exact retired saved-evidence references without reopening row bytes.

This is an isolated dry-run review only. No artifact store, credentials, Odoo
transport, deletion, or manual release of a protected-read claim is available.
"""

from __future__ import annotations

from impodo.application.data_version.source_packages import (
    SourcePackageOrigin,
    SourcePackageState,
)
from impodo.application.odoo_saved_data_retention import (
    require_saved_version_retirement_authority,
)
from impodo.application.odoo_saved_data_service import SavedOdooDataService
from impodo.domain.odoo_saved_cleanup import (
    SavedOdooCleanupArtifact,
    SavedOdooCleanupArtifactKind,
    SavedOdooCleanupPlan,
    SavedOdooCleanupPreview,
)
from impodo.domain.odoo_saved_data import MAX_SAVED_ODOO_MODELS
from impodo.domain.project.foundation import MigrationConflictError, require_hash
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.workspace.errors import WorkspaceError


def preview_retired_cleanup(
    service: SavedOdooDataService,
    project_id: str,
    saved_data_id: str,
    version_number: int,
    *,
    actor: Actor,
) -> SavedOdooCleanupPreview:
    """Check the retained receipt, owner, package and current manifest coverage."""

    def prepare() -> SavedOdooCleanupPreview:
        require_saved_version_retirement_authority(service, project_id, actor=actor)
        context = service.repository.retired_cleanup_context(
            project_id, saved_data_id, version_number,
        )
        owner = service.access.require(
            actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=context.workspace_id,
        )
        if (
            owner.project_id != context.project_id
            or owner.data_version_id != context.data_version_id
        ):
            raise WorkspaceError("Retired capture evidence has different ownership")
        package = service.projections.packages.repository.get_source_package(context.data_version_id)
        if (
            package is None or package.project_id != project_id
            or package.data_version_id != context.data_version_id
            or package.content_hash != context.source_package_hash
            or package.state is not SourcePackageState.FROZEN
            or package.origin is not SourcePackageOrigin.ODOO
            or package.files or package.catalogs or package.configurations
        ):
            raise MigrationConflictError("Retired source package cannot be verified")
        package.require_single_context_source()
        manifests = service.provenance.current_manifests(context.workspace_id, actor=actor)
        history = service.provenance.history(
            context.workspace_id, actor=actor, limit=MAX_SAVED_ODOO_MODELS + 1,
        )
        if (
            tuple(sorted((item.model, item.content_hash) for item in manifests)) != context.manifest_hashes
            or tuple(sorted((item.model, item.row_count) for item in manifests)) != context.row_counts
            or {item.content_hash for item in manifests} != {item.content_hash for item in history}
            or len(manifests) != len(history)
            or len(manifests) != len(package.datasets)
        ):
            raise MigrationConflictError("Retired capture manifest coverage or historical references cannot be verified")
        by_dataset = {item.dataset_id: item for item in manifests}
        artifacts: list[SavedOdooCleanupArtifact] = []
        for dataset in package.datasets:
            manifest = by_dataset.get(dataset.dataset_id)
            if (
                manifest is None or manifest.data_version_id != context.data_version_id
                or not isinstance(dataset.source, OdooSourceBinding)
                or dataset.source.model != manifest.model
                or dataset.source.capture_selection_hash != manifest.selection_hash
                or dataset.row_count != manifest.row_count
                or dataset.snapshot_storage_key != manifest.data_storage_key
                or dataset.manifest.get("capture_manifest_hash") != manifest.content_hash
                or dataset.manifest.get("capture_manifest_id") != manifest.manifest_id
                or dataset.manifest.get("data_logical_hash") != manifest.data_logical_hash
                or dataset.manifest.get("parquet_sha256") != manifest.data_sha256
                or dataset.manifest.get("data_size_bytes") != manifest.data_size_bytes
                or dataset.manifest.get("provenance_storage_key") != manifest.provenance_storage_key
                or dataset.manifest.get("provenance_logical_hash") != manifest.provenance_logical_hash
                or dataset.manifest.get("provenance_sha256") != manifest.provenance_sha256
                or dataset.manifest.get("provenance_size_bytes") != manifest.provenance_size_bytes
            ):
                raise MigrationConflictError("Retired package and capture artifact metadata differ")
            artifacts.extend((
                SavedOdooCleanupArtifact(
                    manifest.content_hash, SavedOdooCleanupArtifactKind.VALUES,
                    manifest.data_storage_key, manifest.data_sha256, manifest.data_size_bytes,
                ),
                SavedOdooCleanupArtifact(
                    manifest.content_hash, SavedOdooCleanupArtifactKind.ORIGINS,
                    manifest.provenance_storage_key, manifest.provenance_sha256, manifest.provenance_size_bytes,
                ),
            ))
        return SavedOdooCleanupPreview(
            context,
            tuple(sorted(artifacts, key=lambda item: (item.manifest_hash, item.kind, item.storage_key))),
        )

    return service.local_operation(prepare)


def record_retired_cleanup_plan(
    service: SavedOdooDataService,
    project_id: str,
    saved_data_id: str,
    version_number: int,
    *,
    expected_preview_hash: str,
    operation_id: str,
    actor: Actor,
) -> SavedOdooCleanupPlan:
    """Record exact reviewed metadata only; recheck and reject stale previews."""
    require_hash(expected_preview_hash, "preview_hash")
    fresh = preview_retired_cleanup(service, project_id, saved_data_id, version_number, actor=actor)
    if fresh.content_hash != expected_preview_hash:
        raise MigrationConflictError("Retired cleanup review changed; prepare a new review")
    return service.local_operation(
        lambda: service.repository.record_retired_cleanup_plan(
            fresh, operation_id=operation_id, actor=actor.identity,
        )
    )
