"""Project read-only retention details for one exact authorized saved version."""

from __future__ import annotations

from dataclasses import dataclass

from impodo.application.odoo_saved_data_service import SavedOdooDataService
from impodo.domain.odoo_provenance import OdooProvenanceError
from impodo.domain.odoo_saved_data import SavedOdooDataVersion
from impodo.domain.odoo_saved_data_retention import SavedOdooRetentionReferences
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.errors import WorkspaceError


@dataclass(frozen=True, slots=True)
class SavedOdooRetentionImpact:
    """A current informational view, not a removal preview or approval."""

    version_number: int
    references: SavedOdooRetentionReferences
    captured_payload_bytes: int | None


def saved_version_retention_impact(
    service: SavedOdooDataService,
    project_id: str,
    saved_data_id: str,
    version_number: int,
    *,
    actor: Actor,
) -> SavedOdooRetentionImpact:
    """Read saved-version references and recorded capture sizes, never Odoo."""

    service.get(project_id, saved_data_id, actor=actor)
    version = service.repository.get_version(project_id, saved_data_id, version_number)
    owner = service.access.require(
        actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=version.workspace_id
    )
    if (
        owner.project_id != project_id
        or owner.data_version_id != version.data_version_id
    ):
        raise WorkspaceError("Saved version evidence has different ownership")
    references = service.repository.retention_impact_references(version)
    return SavedOdooRetentionImpact(
        version.version_number, references, _captured_size(service, version, actor)
    )


def _captured_size(
    service: SavedOdooDataService, version: SavedOdooDataVersion, actor: Actor
) -> int | None:
    """Use hash-bound manifest accounting, not physical or reclaimable disk space."""

    try:
        manifests = service.provenance.current_manifests(
            version.workspace_id, actor=actor
        )
    except OdooProvenanceError:
        return None
    if (
        tuple(sorted((item.model, item.content_hash) for item in manifests))
        != version.manifest_hashes
        or tuple(sorted((item.model, item.row_count) for item in manifests))
        != version.row_counts
        or any(item.data_version_id != version.data_version_id for item in manifests)
    ):
        return None
    data_sizes: dict[str, int] = {}
    provenance_sizes: dict[str, int] = {}
    for manifest in manifests:
        if (
            data_sizes.setdefault(manifest.data_storage_key, manifest.data_size_bytes)
            != manifest.data_size_bytes
            or provenance_sizes.setdefault(
                manifest.provenance_storage_key, manifest.provenance_size_bytes
            )
            != manifest.provenance_size_bytes
        ):
            return None
    return sum(data_sizes.values()) + sum(provenance_sizes.values())
