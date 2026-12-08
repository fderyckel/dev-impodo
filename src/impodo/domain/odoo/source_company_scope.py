"""DataVersion-bound source company choices and their protected reference."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime

from impodo.domain.odoo.company_source_authoring import CompanySourceAuthoringReview
from impodo.domain.odoo.company_transfer import (
    OdooVerifiedCompanyChoice,
)
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_aware,
    require_hash,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash


@dataclass(frozen=True, slots=True)
class CompanyArchiveSourceOrigin:
    """Exact retained archive provenance; no live source-generation authority."""

    import_id: str
    import_hash: str
    historical_projection_hash: str
    historical_scope_hash: str
    historical_package_hash: str

    def __post_init__(self) -> None:
        require_uuid(self.import_id, "archive_import_id")
        for name in ("import_hash", "historical_projection_hash", "historical_scope_hash", "historical_package_hash"):
            require_hash(getattr(self, name), name)

    @classmethod
    def from_payload(cls, value: object) -> CompanyArchiveSourceOrigin:
        if not isinstance(value, dict) or set(value) != set(cls.__dataclass_fields__) or not all(isinstance(member, str) for member in value.values()):
            raise MigrationFoundationError("Stored company archive source origin is invalid")
        return cls(**value)


@dataclass(frozen=True, slots=True)
class OdooSourceCompanyScopeReference:
    """Only hashes cross into the source package and ordinary audit data."""

    logical_hash: str
    artifact_hash: str
    archive_origin: CompanyArchiveSourceOrigin | None = None

    def __post_init__(self) -> None:
        require_hash(self.logical_hash, "company_scope_hash")
        require_hash(self.artifact_hash, "company_scope_artifact_hash")

    def to_dict(self) -> dict[str, object]:
        """Serialize the reference without any company identifiers or values."""
        payload: dict[str, object] = asdict(self)
        if self.archive_origin is None:
            payload.pop("archive_origin")
        return payload

    @classmethod
    def from_json(cls, value: str) -> OdooSourceCompanyScopeReference:
        """Validate the exact stored reference shape."""
        payload = json.loads(value)
        if not isinstance(payload, dict) or set(payload) not in (
            {"logical_hash", "artifact_hash"},
            {"logical_hash", "artifact_hash", "archive_origin"},
        ) or not all(isinstance(payload[key], str) for key in ("logical_hash", "artifact_hash")):
            raise MigrationFoundationError("Stored source company choice is invalid")
        origin = CompanyArchiveSourceOrigin.from_payload(payload["archive_origin"]) if "archive_origin" in payload else None
        return cls(payload["logical_hash"], payload["artifact_hash"], origin)


@dataclass(frozen=True, slots=True)
class OdooSourceCompanyScope:
    """Exact verified company choice; serialize only into protected evidence."""

    project_id: str
    data_version_id: str
    generation_hash: str
    choice: OdooVerifiedCompanyChoice = field(repr=False)
    authoring: CompanySourceAuthoringReview | None = field(default=None, repr=False)
    archive_origin: CompanyArchiveSourceOrigin | None = None

    def __post_init__(self) -> None:
        require_uuid(self.project_id, "project_id")
        require_uuid(self.data_version_id, "data_version_id")
        require_hash(self.generation_hash, "generation_hash")
        for identity in (self.choice.discovery.identity, self.choice.selected.identity):
            require_hash(identity.target_hash, "target_hash")
            require_hash(identity.principal_hash, "principal_hash")
            require_hash(identity.permission_hash, "permission_hash")
            require_aware(datetime.fromisoformat(identity.observed_at), "observed_at")
        reviewed = self.authoring
        selected = self.choice.selected
        if reviewed is not None and (
            reviewed.odoo_major != selected.odoo_major
            or reviewed.connection_target_hash != selected.identity.target_hash
            or reviewed.read_principal_hash != selected.identity.principal_hash
        ):
            raise MigrationFoundationError("The authored company source review does not match its company choice.")

    def _payload(self) -> dict[str, object]:
        payload: dict[str, object] = asdict(self)
        # Explicit technical capture contracts have no ordinary editor review.
        # The authored variant binds one additional protected commitment; it
        # preserves the exact historical hash of existing technical scopes.
        if self.authoring is None:
            payload.pop("authoring")
        if self.archive_origin is None:
            payload.pop("archive_origin")
        payload["contract_version"] = (
            (3 if self.authoring is None else 4) if self.archive_origin is not None
            else (1 if self.authoring is None else 2)
        )
        return payload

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
                authoring=(CompanySourceAuthoringReview.from_payload(payload["authoring"])
                           if payload.get("contract_version") in (2, 4) else None),
                archive_origin=(CompanyArchiveSourceOrigin.from_payload(payload["archive_origin"])
                                if payload.get("contract_version") in (3, 4) else None),
                choice=OdooVerifiedCompanyChoice.from_protected_payload(choice),
            )
            if scope.to_protected_json() != canonical_json(payload):
                raise ValueError("Invalid scope shape")
            return scope
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise MigrationFoundationError("Stored source company choice is invalid") from error
