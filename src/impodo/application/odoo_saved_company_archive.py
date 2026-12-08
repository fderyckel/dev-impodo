"""Read-only group archive export and offline evidence validation.

A password-authenticated transport archive is not a reviewed current database
binding, local accepted DataVersion, or transfer approval. Do not route this
variant through the ordinary singleton importer.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid5

from impodo.application.data_version.company_archive_coordinator import (
    CompanyArchiveRestoreCoordinator,
    CompanyArchiveRestoreNavigation,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyVerifiedCaptureModel,
)
from impodo.application.data_version.company_source_projection import (
    AcceptedArchiveCompanyProjection,
    ArchivedCompanySourceProjection,
)
from impodo.application.data_version.source_packages import DataVersionSourcePackage
from impodo.application.odoo_saved_archive_use import (
    ReadHolderAuthority,
)
from impodo.application.odoo_saved_company_data_service import (
    OdooSavedCompanyDataService,
    RetainedCompanyCapture,
)
from impodo.domain.odoo.company_scoped_capture import OdooCapturedCompanyRecord
from impodo.domain.odoo.company_source_projection import (
    CompanyContextRecord,
    CompanyLogicalRecord,
)
from impodo.domain.odoo_source_capture import CancellationProbe
from impodo.domain.project.foundation import (
    FaultInjector,
    MigrationConflictError,
    MigrationFoundationError,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Actor, Capability


@dataclass(frozen=True, slots=True)
class VerifiedCompanyArchive:
    """Value-free receipt of validated original evidence, not local ownership."""

    package_hash: str
    source_version_hash: str
    version_number: int
    odoo_major: int
    company_count: int
    row_counts: tuple[tuple[str, int], ...]

    def __post_init__(self) -> None:
        require_hash(self.package_hash, "archive_package_hash")
        require_hash(self.source_version_hash, "archive_source_version_hash")
        require_revision(self.version_number, "archive_version_number")
        if (
            self.odoo_major not in (19, 20)
            or type(self.company_count) is not int
            or self.company_count < 2
            or not self.row_counts
        ):
            raise MigrationFoundationError(
                "Verified company archive receipt is invalid"
            )

    def receiving_identity(self, project_id: str) -> str:
        """Give this exact transported capture a different receiving Project owner."""
        return str(
            uuid5(
                UUID(require_uuid(project_id, "project_id")),
                f"company-archive:{self.package_hash}",
            )
        )


@dataclass(frozen=True, slots=True, repr=False)
class RetainedCompanyArchiveImport:
    """Independent encrypted archive evidence, not an accepted live source or run."""

    project_id: str
    import_id: str
    verified: VerifiedCompanyArchive
    manifest_artifact_id: str = field(repr=False)
    manifest_logical_hash: str = field(repr=False)
    manifest_artifact_hash: str = field(repr=False)
    encrypted_bytes: int
    contract_version: int = 1

    def __post_init__(self) -> None:
        require_uuid(self.project_id, "project_id")
        require_uuid(self.import_id, "archive_import_id")
        require_uuid(self.manifest_artifact_id, "archive_manifest_artifact_id")
        require_hash(self.manifest_logical_hash, "archive_manifest_logical_hash")
        require_hash(self.manifest_artifact_hash, "archive_manifest_artifact_hash")
        if (
            self.import_id != self.verified.receiving_identity(self.project_id)
            or type(self.encrypted_bytes) is not int
            or self.encrypted_bytes <= 0
            or type(self.contract_version) is not int
            or self.contract_version != 1
        ):
            raise MigrationFoundationError(
                "Retained company archive identity is invalid"
            )

    @property
    def content_hash(self) -> str:
        return content_hash(asdict(self))


@dataclass(frozen=True, slots=True, repr=False)
class RetainedCompanyArchiveMaterial:
    """Verified historical metadata and one-model-at-a-time authenticated rows.

    The context-manager owner must recheck the retained import receipt before
    the caller promotes any staged artifact or local source acceptance.
    """

    retained: RetainedCompanyArchiveImport
    projection: ArchivedCompanySourceProjection
    models: Iterator[tuple[CompanyVerifiedCaptureModel, tuple[OdooCapturedCompanyRecord, ...]]] = field(repr=False)


class CompanySavedArchiveSourceReader(Protocol):
    """Open exact committed receiving archive bytes for local source publication."""

    def open_source(
        self, project_id: str, import_id: str, *, actor: Actor,
        expected_import_hash: str, cancellation: CancellationProbe | None,
    ) -> AbstractContextManager[RetainedCompanyArchiveMaterial]: ...


class CompanySavedArchiveSourcePort(Protocol):
    """Accept and reopen an independently owned archived DataVersion."""

    def project_restore_sources(self, project_id: str, *, actor: Actor) -> dict[str, CompanyArchiveRestoreNavigation]: ...

    def prepare_restore_coordinator(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str, expected_project_revision: int,
        fault: FaultInjector | None = None,
        resume_existing: bool = False,
    ) -> CompanyArchiveRestoreCoordinator: ...

    def reopen_restore_coordinator(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str,
    ) -> CompanyArchiveRestoreCoordinator: ...

    def accept(
        self, project_id: str, import_id: str, *, actor: Actor,
        expected_import_hash: str, expected_project_revision: int,
        cancellation: CancellationProbe | None = None, fault: FaultInjector | None = None,
        resume_existing: bool = False,
    ) -> DataVersionSourcePackage: ...

    def scan(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str,
        consume_logical: Callable[[CompanyLogicalRecord], None] | None = None,
        consume_context: Callable[[CompanyContextRecord, int], None] | None = None,
        cancellation: CancellationProbe | None = None,
    ) -> AcceptedArchiveCompanyProjection: ...


class CompanySavedArchiveImportPort(Protocol):
    """Re-own verified encrypted transport evidence without borrowing live authority."""

    def retain(
        self,
        project_id: str,
        path: Path,
        *,
        password: str,
        actor: Actor,
        cancellation: CancellationProbe | None,
    ) -> RetainedCompanyArchiveImport: ...

    def reopen(
        self,
        project_id: str,
        import_id: str,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None,
    ) -> RetainedCompanyArchiveImport: ...

    def scan(
        self,
        project_id: str,
        import_id: str,
        *,
        actor: Actor,
        expected_import_hash: str,
        consume_logical: Callable[[CompanyLogicalRecord], None] | None,
        consume_context: Callable[[CompanyContextRecord, int], None] | None,
        cancellation: CancellationProbe | None,
    ) -> ArchivedCompanySourceProjection: ...


class CompanySavedArchivePort(Protocol):
    """Transport the exact retained evidence with the shared encrypted codec."""

    def export(
        self,
        retained: RetainedCompanyCapture,
        *,
        destination: Path,
        password: str,
        cancellation: CancellationProbe | None,
    ) -> Path: ...

    def verify(
        self,
        path: Path,
        *,
        password: str,
        cancellation: CancellationProbe | None,
    ) -> VerifiedCompanyArchive: ...


class OdooSavedCompanyArchiveService:
    """Authorize group-native archive actions without admitting live source authority."""

    def __init__(
        self,
        saved_data: OdooSavedCompanyDataService,
        backend: CompanySavedArchivePort,
        *,
        importer: CompanySavedArchiveImportPort | None = None,
        source_acceptor: CompanySavedArchiveSourcePort | None = None,
        read_holder_authority: ReadHolderAuthority | None = None,
    ) -> None:
        self.saved_data = saved_data
        self.backend = backend
        self.importer = importer
        self.source_acceptor = source_acceptor
        self.read_holder_authority = read_holder_authority

    def export_version(
        self,
        project_id: str,
        saved_data_id: str,
        version_number: int,
        *,
        destination: Path,
        password: str,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> Path:
        """Hold the exact archive read claim until transport completes or fails."""
        with self.saved_data.archive_read(
            project_id,
            saved_data_id,
            version_number,
            actor=actor,
            cancellation=cancellation,
            read_holder_authority=self.read_holder_authority,
        ) as retained:
            return self.backend.export(
                retained,
                destination=destination,
                password=password,
                cancellation=cancellation,
            )

    def verify_import(
        self,
        project_id: str,
        path: Path,
        *,
        password: str,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> VerifiedCompanyArchive:
        """Authenticate a complete archived capture offline; create no registry root."""
        project_id = require_uuid(project_id, "project_id")
        for capability in (
            Capability.PROJECT_EDIT,
            Capability.PROTECTED_EVIDENCE_MANAGE,
        ):
            self.saved_data.access.authorization.require(
                actor, capability, project_id=project_id
            )
        return self.backend.verify(path, password=password, cancellation=cancellation)

    def retain_import(
        self,
        project_id: str,
        path: Path,
        *,
        password: str,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> RetainedCompanyArchiveImport:
        """Keep an independent verified copy; do not create a restorable DataVersion."""
        project_id = require_uuid(project_id, "project_id")
        for capability in (
            Capability.PROJECT_EDIT,
            Capability.PROTECTED_EVIDENCE_MANAGE,
        ):
            self.saved_data.access.authorization.require(
                actor, capability, project_id=project_id
            )
        if self.importer is None:
            raise MigrationFoundationError(
                "Independent company archive retention is unavailable"
            )
        return self.importer.retain(
            project_id, path, password=password, actor=actor, cancellation=cancellation
        )

    def reopen_import(
        self,
        project_id: str,
        import_id: str,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> RetainedCompanyArchiveImport:
        """Authenticate retained evidence without the original package or source Odoo."""
        project_id = require_uuid(project_id, "project_id")
        import_id = require_uuid(import_id, "archive_import_id")
        for capability in (Capability.PROJECT_VIEW, Capability.PROTECTED_EVIDENCE_READ):
            self.saved_data.access.authorization.require(
                actor, capability, project_id=project_id
            )
        if self.importer is None:
            raise MigrationFoundationError(
                "Independent company archive retention is unavailable"
            )
        return self.importer.reopen(
            project_id, import_id, actor=actor, cancellation=cancellation
        )

    def scan_import(
        self,
        project_id: str,
        import_id: str,
        *,
        actor: Actor,
        expected_import_hash: str,
        consume_logical: Callable[[CompanyLogicalRecord], None] | None = None,
        consume_context: Callable[[CompanyContextRecord, int], None] | None = None,
        cancellation: CancellationProbe | None = None,
    ) -> ArchivedCompanySourceProjection:
        """Read common typed historical source rows; return no live source authority.

        Consumers must hold only disposable local candidates until this method
        returns. Neither a callback nor the receiving archive receipt confers
        DataVersion acceptance, matching or destination-write authority.
        """
        project_id = require_uuid(project_id, "project_id")
        import_id = require_uuid(import_id, "archive_import_id")
        require_hash(expected_import_hash, "retained_import_hash")
        if consume_logical is None and consume_context is None:
            raise MigrationFoundationError(
                "Choose a company archive projection consumer"
            )
        for capability in (Capability.PROJECT_VIEW, Capability.PROTECTED_EVIDENCE_READ):
            self.saved_data.access.authorization.require(
                actor, capability, project_id=project_id
            )
        if self.importer is None:
            raise MigrationFoundationError(
                "Independent company archive retention is unavailable"
            )
        projection = self.importer.scan(
            project_id,
            import_id,
            actor=actor,
            expected_import_hash=expected_import_hash,
            consume_logical=consume_logical,
            consume_context=consume_context,
            cancellation=cancellation,
        )
        receipt = projection.receipt
        if (
            receipt.receiving_project_id != project_id
            or receipt.archive_import_id != import_id
            or receipt.retained_import_hash != expected_import_hash
        ):
            raise MigrationConflictError(
                "Retained company archive projection authority changed"
            )
        for capability in (Capability.PROJECT_VIEW, Capability.PROTECTED_EVIDENCE_READ):
            self.saved_data.access.authorization.require(
                actor, capability, project_id=project_id
            )
        return projection

    def accept_source_import(
        self, project_id: str, import_id: str, *, actor: Actor,
        expected_import_hash: str, expected_project_revision: int,
        cancellation: CancellationProbe | None = None, fault: FaultInjector | None = None,
    ) -> DataVersionSourcePackage:
        """Freeze a receiver-owned archive source without a live database binding."""
        if self.source_acceptor is None:
            raise MigrationFoundationError("Independent company archive source acceptance is unavailable")
        return self.source_acceptor.accept(
            project_id, import_id, actor=actor, expected_import_hash=expected_import_hash,
            expected_project_revision=expected_project_revision, cancellation=cancellation,
            fault=fault,
        )

    def accept_source_import_current_or_resume(
        self, project_id: str, import_id: str, *, actor: Actor,
        expected_import_hash: str, expected_project_revision: int,
        cancellation: CancellationProbe | None = None,
        fault: FaultInjector | None = None,
    ) -> DataVersionSourcePackage:
        """Use current revision for a new import; resume only the exact existing journal."""
        if self.source_acceptor is None:
            raise MigrationFoundationError("Independent company archive source acceptance is unavailable")
        return self.source_acceptor.accept(
            project_id, import_id, actor=actor, expected_import_hash=expected_import_hash,
            expected_project_revision=expected_project_revision, cancellation=cancellation,
            fault=fault, resume_existing=True,
        )

    def prepare_restore_coordinator(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str, expected_project_revision: int,
        fault: FaultInjector | None = None,
    ) -> CompanyArchiveRestoreCoordinator:
        """Create/recover exact local restore preparation, not a destination approval."""
        if self.source_acceptor is None:
            raise MigrationFoundationError("Independent company archive restore preparation is unavailable")
        return self.source_acceptor.prepare_restore_coordinator(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
            expected_project_revision=expected_project_revision, fault=fault,
        )

    def project_restore_sources(self, project_id: str, *, actor: Actor) -> dict[str, CompanyArchiveRestoreNavigation]:
        """Navigation only; each actual archive restore action authenticates its source."""
        if self.source_acceptor is None:
            return {}
        return self.source_acceptor.project_restore_sources(project_id, actor=actor)

    def prepare_restore_coordinator_current_or_resume(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str, expected_project_revision: int,
        fault: FaultInjector | None = None,
    ) -> CompanyArchiveRestoreCoordinator:
        """Create on current revision or resume the exact prior coordinator journal."""
        if self.source_acceptor is None:
            raise MigrationFoundationError("Independent company archive restore preparation is unavailable")
        return self.source_acceptor.prepare_restore_coordinator(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
            expected_project_revision=expected_project_revision, fault=fault, resume_existing=True,
        )

    def reopen_restore_coordinator(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str,
    ) -> CompanyArchiveRestoreCoordinator:
        """Read exact local coordinator ownership, not live source authority."""
        if self.source_acceptor is None:
            raise MigrationFoundationError("Independent company archive restore preparation is unavailable")
        return self.source_acceptor.reopen_restore_coordinator(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
        )

    def scan_accepted_source(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str,
        consume_logical: Callable[[CompanyLogicalRecord], None] | None = None,
        consume_context: Callable[[CompanyContextRecord, int], None] | None = None,
        cancellation: CancellationProbe | None = None,
    ) -> AcceptedArchiveCompanyProjection:
        """Read typed local archive rows without conferring live source authority."""
        if self.source_acceptor is None:
            raise MigrationFoundationError("Independent company archive source acceptance is unavailable")
        return self.source_acceptor.scan(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
            consume_logical=consume_logical, consume_context=consume_context,
            cancellation=cancellation,
        )
