"""DataVersion-bound source company choices and their protected reference."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime

from impodo.domain.odoo.company import OdooCompanySelection
from impodo.domain.odoo.company_transfer import (
    OdooCompanyHierarchyEntry,
    OdooCompanyTransferAccess,
    OdooVerifiedCompanyChoice,
)
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_aware,
    require_hash,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.models import OdooReadIdentity, ProtectedOdooReadContext


@dataclass(frozen=True, slots=True)
class OdooSourceCompanyScopeReference:
    """Only hashes cross into the source package and ordinary audit data."""

    logical_hash: str
    artifact_hash: str

    def __post_init__(self) -> None:
        require_hash(self.logical_hash, "company_scope_hash")
        require_hash(self.artifact_hash, "company_scope_artifact_hash")

    def to_dict(self) -> dict[str, str]:
        """Serialize the reference without any company identifiers or values."""
        return asdict(self)

    @classmethod
    def from_json(cls, value: str) -> OdooSourceCompanyScopeReference:
        """Validate the exact stored reference shape."""
        payload = json.loads(value)
        if not isinstance(payload, dict) or set(payload) != {
            "logical_hash", "artifact_hash",
        } or not all(isinstance(item, str) for item in payload.values()):
            raise MigrationFoundationError("Stored source company choice is invalid")
        return cls(**payload)


@dataclass(frozen=True, slots=True)
class OdooSourceCompanyScope:
    """Exact verified company choice; serialize only into protected evidence."""

    project_id: str
    data_version_id: str
    generation_hash: str
    choice: OdooVerifiedCompanyChoice = field(repr=False)

    def __post_init__(self) -> None:
        require_uuid(self.project_id, "project_id")
        require_uuid(self.data_version_id, "data_version_id")
        require_hash(self.generation_hash, "generation_hash")
        for identity in (self.choice.discovery.identity, self.choice.selected.identity):
            require_hash(identity.target_hash, "target_hash")
            require_hash(identity.principal_hash, "principal_hash")
            require_hash(identity.permission_hash, "permission_hash")
            require_aware(datetime.fromisoformat(identity.observed_at), "observed_at")

    def _payload(self) -> dict[str, object]:
        return {"contract_version": 1, **asdict(self)}

    @property
    def content_hash(self) -> str:
        """Bind the exact verified choice to its DataVersion and generation."""
        return content_hash(self._payload())

    def to_protected_json(self) -> str:
        """Encode the restricted payload only for authenticated encryption."""
        return canonical_json(self._payload())

    @classmethod
    def from_protected_json(cls, value: str) -> OdooSourceCompanyScope:
        """Reconstruct and revalidate the complete current evidence contract."""
        try:
            payload = json.loads(value)
            choice = payload["choice"]
            scope = cls(
                project_id=payload["project_id"],
                data_version_id=payload["data_version_id"],
                generation_hash=payload["generation_hash"],
                choice=OdooVerifiedCompanyChoice(
                    database_scope_hash=choice["database_scope_hash"],
                    discovery=_decode_access(choice["discovery"]),
                    selected=_decode_access(choice["selected"]),
                ),
            )
            if scope.to_protected_json() != canonical_json(payload):
                raise ValueError("Invalid scope shape")
            return scope
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise MigrationFoundationError("Stored source company choice is invalid") from error


def _decode_access(payload: dict) -> OdooCompanyTransferAccess:
    identity = payload["identity"]
    context = payload["context"]
    return OdooCompanyTransferAccess(
        odoo_major=payload["odoo_major"],
        identity=OdooReadIdentity(**{
            **identity, "readable_models": tuple(identity["readable_models"]),
        }),
        context=ProtectedOdooReadContext(
            primary_company_id=context["primary_company_id"],
            allowed_company_ids=tuple(context["allowed_company_ids"]),
        ),
        companies=tuple(
            OdooCompanyHierarchyEntry(
                company=OdooCompanySelection(**item["company"]),
                parent_company_id=item["parent_company_id"],
                root_company_id=item["root_company_id"],
            )
            for item in payload["companies"]
        ),
    )
