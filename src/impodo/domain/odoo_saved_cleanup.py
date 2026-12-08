"""Bind a retired saved version to a metadata-only cleanup assessment.

An assessment is not a deletion receipt or permission. It records only the
published capture's exact references and recorded sizes while all bytes stay
pinned. Unregistered or historical artifacts are outside its scope.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import PurePosixPath

from impodo.domain.odoo_saved_data import validate_saved_model_coverage
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_aware,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import ActorIdentity


@dataclass(frozen=True, slots=True)
class SavedOdooRetiredCleanupContext:
    """Exact isolated retired registry state required by a dry-run assessment."""

    project_id: str
    saved_data_id: str
    version_number: int
    workspace_id: str
    data_version_id: str
    version_hash: str
    retirement_hash: str
    definition_revision: int
    data_version_revision: int
    source_package_hash: str
    manifest_hashes: tuple[tuple[str, str], ...]
    row_counts: tuple[tuple[str, int], ...]
    reference_counts: tuple[int, ...]

    def __post_init__(self) -> None:
        for name in ("project_id", "saved_data_id", "workspace_id", "data_version_id"):
            require_uuid(getattr(self, name), name)
        for name in ("version_number", "definition_revision", "data_version_revision"):
            require_revision(getattr(self, name), name)
        for name in ("version_hash", "retirement_hash", "source_package_hash"):
            require_hash(getattr(self, name), name)
        validate_saved_model_coverage(self.manifest_hashes, self.row_counts)
        if (
            len(self.reference_counts) != 9
            or any(type(count) is not int or count < 0 for count in self.reference_counts)
            or self.reference_counts[0] < 1
            or self.reference_counts[1] != 1
            or self.reference_counts[2] > 1
            or self.reference_counts[3:6] != (0, 0, 0)
            or self.reference_counts[6:8] != (1, 1)
            or self.reference_counts[8] != 0
        ):
            raise MigrationFoundationError("Retired capture isolation cannot be verified")


class SavedOdooCleanupArtifactKind(StrEnum):
    VALUES = "VALUES"
    ORIGINS = "ORIGINS"


@dataclass(frozen=True, slots=True, repr=False)
class SavedOdooCleanupArtifact:
    """Exact metadata reference, scoped to the context's owning DataVersion."""

    manifest_hash: str
    kind: SavedOdooCleanupArtifactKind
    storage_key: str
    artifact_hash: str
    recorded_bytes: int

    def __post_init__(self) -> None:
        require_hash(self.manifest_hash, "manifest_hash")
        require_hash(self.artifact_hash, "artifact_hash")
        object.__setattr__(self, "kind", SavedOdooCleanupArtifactKind(self.kind))
        path = PurePosixPath(self.storage_key)
        if (
            not self.storage_key or len(self.storage_key) > 512
            or path.is_absolute() or str(path) != self.storage_key
            or ".." in path.parts or "\\" in self.storage_key
            or type(self.recorded_bytes) is not int or self.recorded_bytes < 0
            or (self.kind is SavedOdooCleanupArtifactKind.ORIGINS and not self.recorded_bytes)
        ):
            raise MigrationFoundationError("Cleanup artifact metadata is invalid")


@dataclass(frozen=True, slots=True, repr=False)
class SavedOdooCleanupPreview:
    """Current recorded candidate references, not physical storage inspection."""

    context: SavedOdooRetiredCleanupContext
    artifacts: tuple[SavedOdooCleanupArtifact, ...]

    def __post_init__(self) -> None:
        expected = {
            (manifest_hash, kind)
            for _, manifest_hash in self.context.manifest_hashes
            for kind in SavedOdooCleanupArtifactKind
        }
        actual = {(item.manifest_hash, item.kind) for item in self.artifacts}
        if (
            actual != expected or len(self.artifacts) != len(expected)
            or len({(item.kind, item.storage_key) for item in self.artifacts}) != len(expected)
            or self.artifacts != tuple(sorted(
                self.artifacts, key=lambda item: (item.manifest_hash, item.kind, item.storage_key)
            ))
        ):
            raise MigrationFoundationError("Cleanup artifact coverage cannot be verified")

    @property
    def content_hash(self) -> str:
        """Bind exactly the reviewed context and published artifact references."""
        return content_hash(asdict(self))

    @property
    def recorded_bytes(self) -> int:
        """Recorded logical accounting only; never reclaimable bytes."""
        return sum(item.recorded_bytes for item in self.artifacts)


@dataclass(frozen=True, slots=True, repr=False)
class SavedOdooCleanupPlan:
    """Immutable metadata-only review receipt. It grants no removal authority."""

    operation_id: str
    preview: SavedOdooCleanupPreview
    actor: ActorIdentity
    recorded_at: datetime

    def __post_init__(self) -> None:
        require_uuid(self.operation_id, "operation_id")
        require_aware(self.recorded_at, "recorded_at")

    @property
    def content_hash(self) -> str:
        return content_hash(asdict(self))
