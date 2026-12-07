"""Describe retained saved-version references and durable retirement evidence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum

from impodo.domain.project.foundation import (
    MigrationConflictError,
    require_aware,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.run.models import MigrationRunState
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import ActorIdentity

MAX_RETENTION_RUN_DETAILS = 50


@dataclass(frozen=True, slots=True)
class SavedOdooRunReference:
    """A value-free summary of a run that uses the exact saved DataVersion."""

    run_number: int
    status: MigrationRunState
    capture_run: bool


class SavedOdooRetirementBlocker(StrEnum):
    """Identify why the exact selected version cannot be retired."""

    LATEST = "LATEST"
    LATEST_UNAVAILABLE = "LATEST_UNAVAILABLE"
    MULTIPLE_SAVED_REFERENCES = "MULTIPLE_SAVED_REFERENCES"
    CURRENT_SOURCE = "CURRENT_SOURCE"
    OTHER_CAPTURE = "OTHER_CAPTURE"
    RESTORE_REFERENCE = "RESTORE_REFERENCE"
    CHILD_DATA_VERSION = "CHILD_DATA_VERSION"
    DESTINATION_PROFILE = "DESTINATION_PROFILE"
    RUN_REFERENCE = "RUN_REFERENCE"
    OTHER_WORKSPACE = "OTHER_WORKSPACE"
    OPEN_CAPTURE = "OPEN_CAPTURE"

    @property
    def explanation(self) -> str:
        """Describe the required change without exposing internal identifiers."""
        return {
            self.LATEST: "Keep the latest complete version available. Save a newer version before retiring this one.",
            self.LATEST_UNAVAILABLE: "The latest saved version cannot be verified. Review the saved configuration first.",
            self.MULTIPLE_SAVED_REFERENCES: "Other saved versions use these records. Keep this version while those references remain.",
            self.CURRENT_SOURCE: "The records belong to a current source configuration. Keep them until that configuration no longer uses them.",
            self.OTHER_CAPTURE: "Another capture operation uses these records. Keep this version until that reference is resolved.",
            self.RESTORE_REFERENCE: "A restore generation uses these records. Keep its original evidence.",
            self.CHILD_DATA_VERSION: "A child Data version depends on these records. Keep the parent version.",
            self.DESTINATION_PROFILE: "A saved destination still uses the capture workspace. Keep this version until the destination reference is resolved.",
            self.RUN_REFERENCE: "An active, incomplete, or additional run uses these records. Keep this version until those references are resolved.",
            self.OTHER_WORKSPACE: "Another workspace uses these records. Keep this version while that workspace remains.",
            self.OPEN_CAPTURE: "The originating capture workspace is open. Retirement is available only after it has been closed.",
        }[self]


@dataclass(frozen=True, slots=True)
class SavedOdooRetentionReferences:
    """Count direct references, including runs not yet bound as restores."""

    latest: bool
    saved_version_count: int
    data_version_saved_references: int
    capture_operation_count: int
    restore_binding_count: int
    child_data_version_count: int
    credential_profile_count: int
    run_count: int
    workspace_count: int
    runs: tuple[SavedOdooRunReference, ...]
    definition_revision: int
    retirement_blockers: tuple[SavedOdooRetirementBlocker, ...]


class SavedOdooVersionRetiredError(MigrationConflictError):
    """Prevent new use while preserving the exact historical saved version."""

    def __init__(self) -> None:
        super().__init__(
            "This saved Odoo version has been retired. Choose another retained version."
        )


@dataclass(frozen=True, slots=True)
class SavedOdooVersionRetirement:
    """Bind one deliberate retirement; its artifacts are still cleanup-pinned."""

    project_id: str
    saved_data_id: str
    version_number: int
    data_version_id: str
    version_hash: str
    operation_id: str
    expected_revision: int
    actor: ActorIdentity
    retired_at: datetime

    def __post_init__(self) -> None:
        for name in ("project_id", "saved_data_id", "data_version_id", "operation_id"):
            require_uuid(getattr(self, name), name)
        require_revision(self.version_number, "version_number")
        require_revision(self.expected_revision, "expected_revision")
        require_hash(self.version_hash, "version_hash")
        require_aware(self.retired_at, "retired_at")

    @property
    def content_hash(self) -> str:
        """Identify the complete immutable retirement receipt."""
        return content_hash(asdict(self))
