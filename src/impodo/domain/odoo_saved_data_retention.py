"""Describe retained saved-version references and durable retirement evidence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum

from impodo.domain.odoo_saved_company_data import SavedOdooCompanyDataVersion
from impodo.domain.odoo_saved_data import SavedOdooDataVersion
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


class SavedOdooVersionUseKind(StrEnum):
    """Name the protected operation holding an immutable saved version."""

    ARCHIVE = "ARCHIVE"
    COMPARISON = "COMPARISON"
    RESTORE = "RESTORE"


@dataclass(frozen=True, slots=True)
class SavedOdooVersionUse:
    """A durable shared-read claim incompatible with exclusive retirement.

    There is intentionally no time-based expiry or implicit takeover. A stopped
    process cannot prove that all outstanding readers have stopped. A claim
    remains protective until the exact holder releases it.
    """

    use_id: str
    project_id: str
    saved_data_id: str
    version_number: int
    workspace_id: str
    data_version_id: str
    version_hash: str
    kind: SavedOdooVersionUseKind
    actor: ActorIdentity
    acquired_at: datetime

    def __post_init__(self) -> None:
        for name in (
            "use_id", "project_id", "saved_data_id", "workspace_id", "data_version_id",
        ):
            require_uuid(getattr(self, name), name)
        require_revision(self.version_number, "version_number")
        require_hash(self.version_hash, "version_hash")
        object.__setattr__(self, "kind", SavedOdooVersionUseKind(self.kind))
        require_aware(self.acquired_at, "acquired_at")

    @classmethod
    def for_version(
        cls, version: SavedOdooDataVersion | SavedOdooCompanyDataVersion, *, use_id: str,
        actor: ActorIdentity, kind: SavedOdooVersionUseKind, acquired_at: datetime,
    ) -> SavedOdooVersionUse:
        """Bind the exact validated version to one new independent use."""
        return cls(
            use_id, version.project_id, version.saved_data_id, version.version_number,
            version.workspace_id, version.data_version_id, version.content_hash,
            kind, actor, acquired_at,
        )

    @property
    def content_hash(self) -> str:
        """Hash the immutable claim, excluding the later release marker."""
        return content_hash(asdict(self))


@dataclass(frozen=True, slots=True)
class SavedOdooReadHolder:
    """Immutable identity of a local OS-owned lock acquired before a claim."""

    holder_id: str
    device: int
    inode: int
    file_hash: str

    def __post_init__(self) -> None:
        require_uuid(self.holder_id, "holder_id")
        require_hash(self.file_hash, "holder_file_hash")
        if (
            type(self.device) is not int or self.device < 0
            or type(self.inode) is not int or self.inode < 1
        ):
            raise MigrationConflictError("The saved-data holder file identity is unavailable")

    @property
    def content_hash(self) -> str:
        """Hash the immutable original local lock identity."""
        return content_hash(asdict(self))


@dataclass(frozen=True, slots=True)
class SavedOdooReadUseEvidence:
    """Bind the exact whole read operation to its original local holder proof."""

    claim: SavedOdooVersionUse
    holder: SavedOdooReadHolder | None
    companions: tuple[SavedOdooVersionUse, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "companions", tuple(sorted(self.companions, key=lambda item: item.use_id)))
        claims = self.claims
        if self.holder is None:
            if self.companions:
                raise MigrationConflictError("An unproved read cannot assert companion claims")
            return
        if (
            len({item.use_id for item in claims}) != len(claims)
            or any(
                (item.project_id, item.saved_data_id, item.kind, item.actor, item.acquired_at)
                != (self.claim.project_id, self.claim.saved_data_id, self.claim.kind, self.claim.actor, self.claim.acquired_at)
                for item in claims
            )
            or (
                self.claim.kind is SavedOdooVersionUseKind.COMPARISON
                and (len(claims) != 2 or abs(claims[0].version_number - claims[1].version_number) != 1)
            )
            or (self.claim.kind is not SavedOdooVersionUseKind.COMPARISON and len(claims) != 1)
        ):
            raise MigrationConflictError("The exact saved-data read group is incomplete")

    @property
    def claims(self) -> tuple[SavedOdooVersionUse, ...]:
        """Return all claims protected by the same original descriptor."""
        return tuple(sorted((self.claim, *self.companions), key=lambda item: item.use_id))

    @property
    def batch_hash(self) -> str:
        """Hash the complete immutable claim membership independent of selection."""
        return saved_read_batch_hash(tuple((item.use_id, item.content_hash) for item in self.claims))

    @property
    def content_hash(self) -> str:
        """Bind the selected claim, entire batch and holder into a review identity."""
        payload = asdict(self)
        if not self.companions:
            # Preserve the exact singleton review hash committed by v11.
            payload.pop("companions")
        return content_hash(payload)


def saved_read_batch_hash(identities: tuple[tuple[str, str], ...]) -> str:
    """Bind exact claim identifiers and hashes in deterministic order."""
    return content_hash(tuple(sorted(identities)))


@dataclass(frozen=True, slots=True)
class SavedOdooReadUseRecovery:
    """Audit explicit abandoned-read recovery, not normal holder release."""

    use_id: str
    evidence_hash: str
    actor: ActorIdentity
    recovered_at: datetime

    def __post_init__(self) -> None:
        require_uuid(self.use_id, "use_id")
        require_hash(self.evidence_hash, "read_use_evidence_hash")
        require_aware(self.recovered_at, "read_recovered_at")

    @property
    def content_hash(self) -> str:
        """Bind the audited explicit release to its exact reviewed evidence."""
        return content_hash(asdict(self))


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
    PENDING_WORK = "PENDING_WORK"
    PROTECTED_USE = "PROTECTED_USE"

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
            self.PENDING_WORK: "Finish or recover pending project operations on this capture before changing saved-version retention.",
            self.PROTECTED_USE: "Finish the protected saved-data read or restore preparation before changing retention. An interrupted read needs verified recovery; elapsed time cannot release its claim.",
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
    internal_capture_workspace_revision: int | None
    internal_capture_close_blocker: str | None
    protected_use_count: int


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
