"""Value-free ownership of an explicit archive-origin group restore coordinator."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid5

from impodo.application.data_version.company_acceptance_receipt import (
    CompanyArchiveSourceAcceptanceReceipt,
)
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_aware,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash


@dataclass(frozen=True, slots=True)
class CompanyArchiveRestoreCoordinator:
    """Local preparation authority only; never a live source or a write grant."""

    acceptance: CompanyArchiveSourceAcceptanceReceipt
    expected_project_revision: int
    run_number: int
    created_at: datetime

    def __post_init__(self) -> None:
        require_revision(self.expected_project_revision, "project_revision")
        require_revision(self.run_number, "run_number")
        require_aware(self.created_at, "created_at")

    @staticmethod
    def identity(data_version_id: str, role: str) -> str:
        if role not in ("operation", "run", "workspace"):
            raise MigrationFoundationError("Unsupported archive coordinator owner")
        return str(uuid5(UUID(data_version_id), f"company-archive-coordinator:{role}"))

    @property
    def operation_id(self) -> str:
        return self.identity(self.acceptance.data_version_id, "operation")

    @property
    def migration_run_id(self) -> str:
        return self.identity(self.acceptance.data_version_id, "run")

    @property
    def workspace_id(self) -> str:
        return self.identity(self.acceptance.data_version_id, "workspace")

    def to_dict(self) -> dict[str, object]:
        return {
            "contract_version": 1,
            "origin": "ENCRYPTED_ARCHIVE",
            "acceptance": self.acceptance.to_dict(),
            "expected_project_revision": self.expected_project_revision,
            "run_number": self.run_number,
            "created_at": self.created_at.isoformat(),
        }

    @property
    def request_hash(self) -> str:
        """Bind deterministic identity and exact accepted source, before creating roots."""
        return content_hash({
            "kind": "COMPANY_ARCHIVE_RESTORE_COORDINATOR",
            "acceptance": self.acceptance.to_dict(),
            "expected_project_revision": self.expected_project_revision,
        })

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict())

    @classmethod
    def from_dict(cls, value: object) -> CompanyArchiveRestoreCoordinator:
        try:
            if not isinstance(value, Mapping):
                raise TypeError("shape")
            result = cls(
                CompanyArchiveSourceAcceptanceReceipt.from_dict(value["acceptance"]),
                value["expected_project_revision"],
                value["run_number"],
                datetime.fromisoformat(value["created_at"]),
            )
            if canonical_json(result.to_dict()) != canonical_json(value):
                raise ValueError("shape")
            return result
        except (TypeError, ValueError, KeyError) as error:
            raise MigrationFoundationError(
                "Stored company archive restore coordinator is invalid"
            ) from error


@dataclass(frozen=True, slots=True)
class CompanyArchiveRestoreNavigation:
    """Navigation-only source owner, not a prepared destination or data admission."""

    data_version_id: str
    acceptance_request_hash: str
    coordinator_state: str | None

    def __post_init__(self) -> None:
        require_uuid(self.data_version_id, "data_version_id")
        require_hash(self.acceptance_request_hash, "archive_acceptance_request_hash")
        if self.coordinator_state not in (None, "PENDING", "COMMITTED"):
            raise MigrationFoundationError("Archive restore navigation state is invalid")
