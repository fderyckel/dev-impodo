"""Value-free binding for an authenticated multi-company source acceptance."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime

from impodo.domain.project.foundation import (
    MigrationFoundationError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
    require_aware,
    require_hash,
    require_revision,
    require_uuid,
    required_text,
)
from impodo.domain.serialization import content_hash

MULTI_COMPANY_ACCEPTED_SOURCE_MESSAGE = "This accepted multi-company Data version requires the multi-company transfer workflow."


@dataclass(frozen=True, slots=True)
class CompanySourceAcceptanceReceipt:
    """Bind the exact authenticated capture to one durable acceptance intent.

    This receipt contains local owner identities and evidence digests, not
    source company IDs, captured values, credentials or Odoo endpoints.
    The accepting application must authenticate the artifacts before issuing it.
    """

    project_id: str
    data_version_id: str
    package_revision: int
    package_hash: str
    scope_hash: str
    generation_hash: str
    database_scope_hash: str
    source_binding_hash: str
    source_workspace_id: str
    organization_id: str
    expected_data_version_revision: int
    operation_id: str

    def __post_init__(self) -> None:
        for key in (
            "project_id",
            "data_version_id",
            "source_workspace_id",
            "operation_id",
        ):
            require_uuid(getattr(self, key), key)
        for key in (
            "package_hash",
            "scope_hash",
            "generation_hash",
            "database_scope_hash",
            "source_binding_hash",
        ):
            require_hash(getattr(self, key), key)
        require_revision(self.package_revision, "package_revision")
        require_revision(
            self.expected_data_version_revision, "expected_data_version_revision"
        )
        if (
            required_text(self.organization_id, "organization_id", maximum=200)
            != self.organization_id
        ):
            raise MigrationFoundationError(
                "Company acceptance organization identity is invalid"
            )

    def to_dict(self) -> dict[str, object]:
        """Persist the complete current value-free receipt without private evidence."""
        return {"contract_version": 1, **asdict(self)}

    @property
    def request_hash(self) -> str:
        """Retain one exact meaning across interrupted acceptance attempts."""
        return content_hash(
            {"kind": "COMPANY_SOURCE_ACCEPTANCE", "receipt": self.to_dict()}
        )

    def require_intent(self, intent: MigrationOperationIntent) -> datetime:
        """Verify the exact shared freeze journal contract, independent of the caller.

        Acceptance replay additionally checks the original actor. Historical
        evidence readers instead authorize the current reader and require a
        committed intent with this exact freeze time and package.
        """
        if (
            intent.owner_kind != "DATA_VERSION"
            or intent.owner_id != self.data_version_id
            or intent.project_id != self.project_id
            or intent.kind is not MigrationOperationKind.DATA_VERSION_FREEZE
            or intent.operation_id != self.operation_id
            or intent.request_hash != self.request_hash
            or intent.expected_revision != self.expected_data_version_revision
            or intent.detail.get("company_acceptance") != self.to_dict()
            or intent.detail.get("data_version_id") != self.data_version_id
            or intent.detail.get("package_hash") != self.package_hash
            or intent.detail.get("package_revision") != self.package_revision
            or set(intent.detail)
            != {
                "data_version_id",
                "frozen_at",
                "package_hash",
                "package_revision",
                "company_acceptance",
            }
            or intent.state is MigrationOperationState.FAILED
            or (
                intent.state is MigrationOperationState.COMMITTED
                and intent.result != {"data_version_id": self.data_version_id}
            )
        ):
            raise MigrationOperationReplayError(
                "Company acceptance intent is stale or belongs to another request"
            )
        try:
            frozen_at = datetime.fromisoformat(str(intent.detail["frozen_at"]))
            require_aware(frozen_at, "frozen_at")
        except ValueError as error:
            raise MigrationOperationReplayError(
                "Company acceptance intent has invalid freeze evidence"
            ) from error
        return frozen_at

    @classmethod
    def from_dict(cls, value: object) -> CompanySourceAcceptanceReceipt:
        """Reject any incomplete or retired receipt rather than infer acceptance."""
        if not isinstance(value, Mapping):
            raise MigrationFoundationError(
                "Stored company acceptance receipt is invalid"
            )
        payload = dict(value)
        if (
            set(payload) != {*cls.__dataclass_fields__, "contract_version"}
            or type(payload.get("contract_version")) is not int
            or payload.pop("contract_version") != 1
            or any(
                type(payload[key]) is not int
                if key in {"package_revision", "expected_data_version_revision"}
                else not isinstance(payload[key], str)
                for key in cls.__dataclass_fields__
            )
        ):
            raise MigrationFoundationError(
                "Stored company acceptance receipt is invalid"
            )
        return cls(**payload)
