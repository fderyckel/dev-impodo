"""Value-free current company mapping selection over the shared group owner."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import UUID, uuid5

from impodo.application.data_version.company_acceptance_receipt import (
    CompanyCaptureAcceptanceReceipt,
    CompanySourceAcceptanceReceipt,
    decode_company_capture_acceptance,
)
from impodo.application.data_version.company_archive_coordinator import (
    CompanyArchiveRestoreCoordinator,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftArtifactReference,
    CompanyGroupDraftAuthority,
    CompanyGroupDraftOwner,
    group_destination_organization_id,
    require_group_source_authority,
)
from impodo.domain.odoo.company import MAX_ODOO_COMPANY_CONTEXTS
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_aware,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import ActorIdentity


def company_mapping_group_id(source_workspace_id: str) -> str:
    """One browser group owner per exact accepted source workspace."""
    return str(uuid5(UUID(require_uuid(source_workspace_id, "source_workspace_id")), "company-transfer-group"))


@dataclass(frozen=True, slots=True, repr=False)
class CompanyMappingSelectionRequest:
    """Exact checked mapping, source receipt and destination authority, not approval."""

    owner: CompanyGroupDraftOwner
    operation_id: str
    expected_revision: int | None
    acceptance: CompanyCaptureAcceptanceReceipt
    mapping_hash: str
    authority: CompanyGroupDraftAuthority
    company_count: int
    archive_coordinator: CompanyArchiveRestoreCoordinator | None = None
    archive_destination_organization_id: str | None = None
    archive_historical_database_scope_hash: str | None = None

    def __post_init__(self) -> None:
        require_uuid(self.operation_id, "operation_id")
        if self.expected_revision is not None:
            require_revision(self.expected_revision)
        require_hash(self.mapping_hash, "company_mapping_hash")
        if (
            self.owner.group_id != company_mapping_group_id(self.owner.source_workspace_id)
            or self.owner.project_id != self.acceptance.project_id
            or self.owner.data_version_id != self.acceptance.data_version_id
            or type(self.company_count) is not int
            or not 1 <= self.company_count <= MAX_ODOO_COMPANY_CONTEXTS
        ):
            raise MigrationFoundationError("Company mapping selection authority is invalid")
        require_group_source_authority(
            self.owner, self.authority, self.acceptance, self.archive_coordinator,
            self.archive_destination_organization_id, self.archive_historical_database_scope_hash,
        )

    @property
    def source_archive_coordinator(self) -> CompanyArchiveRestoreCoordinator | None:
        return self.archive_coordinator

    @property
    def destination_organization_id(self) -> str:
        return group_destination_organization_id(self.acceptance, self.archive_destination_organization_id)

    @property
    def historical_database_scope_hash(self) -> str:
        if isinstance(self.acceptance, CompanySourceAcceptanceReceipt):
            return self.acceptance.database_scope_hash
        if self.archive_historical_database_scope_hash is None:
            raise MigrationFoundationError("Archive source database history is missing")
        return self.archive_historical_database_scope_hash

    @property
    def revision(self) -> int:
        return (self.expected_revision or 0) + 1

    @property
    def request_hash(self) -> str:
        return content_hash(self.to_dict())

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "contract_version": 1,
            "owner": asdict(self.owner),
            "operation_id": self.operation_id,
            "expected_revision": self.expected_revision,
            "acceptance": self.acceptance.to_dict(),
            "mapping_hash": self.mapping_hash,
            "authority": asdict(self.authority),
            "company_count": self.company_count,
        }
        if self.archive_coordinator is not None:
            result.update({
                "contract_version": 2, "origin": "ENCRYPTED_ARCHIVE",
                "archive_coordinator": self.archive_coordinator.to_dict(),
                "archive_destination_organization_id": self.archive_destination_organization_id,
                "archive_historical_database_scope_hash": self.archive_historical_database_scope_hash,
            })
        return result

    @classmethod
    def from_dict(cls, value: object) -> CompanyMappingSelectionRequest:
        try:
            if not isinstance(value, Mapping):
                raise TypeError("shape")
            result = cls(
                CompanyGroupDraftOwner(**value["owner"]),
                value["operation_id"], value["expected_revision"],
                decode_company_capture_acceptance(value["acceptance"]),
                value["mapping_hash"], CompanyGroupDraftAuthority(**value["authority"]),
                value["company_count"],
                CompanyArchiveRestoreCoordinator.from_dict(value["archive_coordinator"])
                    if value.get("origin") == "ENCRYPTED_ARCHIVE" else None,
                value.get("archive_destination_organization_id"),
                value.get("archive_historical_database_scope_hash"),
            )
            if canonical_json(result.to_dict()) != canonical_json(value):
                raise ValueError("shape")
            return result
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise MigrationFoundationError("Stored company mapping selection is invalid") from error


@dataclass(frozen=True, slots=True, repr=False)
class CompanyMappingSelectionReceipt:
    request: CompanyMappingSelectionRequest
    artifact: CompanyGroupDraftArtifactReference
    actor: ActorIdentity
    created_at: datetime

    def __post_init__(self) -> None:
        require_aware(self.created_at, "created_at")

    @property
    def revision(self) -> int:
        return self.request.revision

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict())

    def to_dict(self) -> dict[str, object]:
        return {
            "contract_version": 1,
            "request": self.request.to_dict(), "artifact": asdict(self.artifact),
            "actor": asdict(self.actor), "created_at": self.created_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, value: object) -> CompanyMappingSelectionReceipt:
        try:
            if not isinstance(value, Mapping):
                raise TypeError("shape")
            receipt = cls(
                CompanyMappingSelectionRequest.from_dict(value["request"]),
                CompanyGroupDraftArtifactReference(**value["artifact"]),
                ActorIdentity(**value["actor"]), datetime.fromisoformat(value["created_at"]),
            )
            if canonical_json(receipt.to_dict()) != canonical_json(value):
                raise ValueError("shape")
            return receipt
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise MigrationFoundationError("Stored company mapping receipt is invalid") from error
