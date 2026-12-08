"""Retained company-set evidence; never an ordinary singleton SourceSelection."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime

from impodo.domain.odoo.company import MAX_ODOO_COMPANY_CONTEXTS
from impodo.domain.odoo_saved_data import (
    SAVED_ODOO_COMPANY_SET_KIND,
    SavedOdooDataDefinition,
    validate_saved_model_coverage,
)
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_aware,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.workspace.errors import WorkspaceError


class SavedOdooCompanySetWorkflowError(WorkspaceError):
    """The caller attempted a singleton-only action on retained company evidence."""

    def __init__(self) -> None:
        super().__init__(
            "This multi-company saved set is retained for the group workflow. "
            "Singleton refresh, restore, package download and retirement are not supported for it."
        )


def require_singleton_saved_definition(definition: SavedOdooDataDefinition) -> None:
    """Fail closed at ordinary repository boundaries before accessing artifacts."""
    if definition.is_company_set:
        raise SavedOdooCompanySetWorkflowError()


@dataclass(frozen=True, slots=True)
class SavedOdooCompanyConfiguration:
    """Capture meaning references authenticated company/model choices by digest.

    Actual company identities and model rules remain in the protected accepted
    root capture. No source identifiers or values enter this configuration.
    """

    company_count: int
    company_set_hash: str
    model_selection_hashes: tuple[tuple[str, str], ...]
    retention_request_hash: str
    capture_kind: str = SAVED_ODOO_COMPANY_SET_KIND
    contract_version: int = 1

    def __post_init__(self) -> None:
        if (
            self.capture_kind != SAVED_ODOO_COMPANY_SET_KIND
            or type(self.contract_version) is not int
            or self.contract_version != 1
            or type(self.company_count) is not int
            or not 2 <= self.company_count <= MAX_ODOO_COMPANY_CONTEXTS
        ):
            raise MigrationFoundationError(
                "Saved multi-company configuration is invalid"
            )
        require_hash(self.company_set_hash, "company_set_hash")
        require_hash(self.retention_request_hash, "retention_request_hash")
        validate_saved_model_coverage(
            self.model_selection_hashes,
            tuple((model, 0) for model, _ in self.model_selection_hashes),
        )

    def encode(self) -> str:
        """Serialize the explicit value-free group variant."""
        return canonical_json(asdict(self))

    @classmethod
    def from_definition(
        cls, definition: SavedOdooDataDefinition
    ) -> SavedOdooCompanyConfiguration:
        """Require the exact canonical group configuration, not singleton settings."""
        if not definition.is_company_set:
            raise MigrationFoundationError(
                "A retained multi-company saved set is required"
            )
        try:
            payload = json.loads(definition.config_json)
            result = cls(
                company_count=payload["company_count"],
                company_set_hash=payload["company_set_hash"],
                model_selection_hashes=tuple(
                    tuple(pair) for pair in payload["model_selection_hashes"]
                ),
                retention_request_hash=payload["retention_request_hash"],
                capture_kind=payload["capture_kind"],
                contract_version=payload["contract_version"],
            )
            if (
                result.encode() != definition.config_json
                or result.company_set_hash != definition.source_company_hash
            ):
                raise ValueError("Invalid group configuration meaning")
            return result
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationFoundationError(
                "Stored multi-company configuration is invalid"
            ) from error


@dataclass(frozen=True, slots=True)
class SavedOdooCompanyDataVersion:
    """Pin one accepted, authenticated logical population and its exact contexts."""

    saved_data_id: str
    project_id: str
    version_number: int
    configuration_revision: int
    workspace_id: str
    data_version_id: str
    data_version_revision: int
    acceptance_request_hash: str
    source_package_hash: str
    source_scope_hash: str
    projection_hash: str
    manifest_hashes: tuple[tuple[str, str], ...]
    row_counts: tuple[tuple[str, int], ...]
    captured_at: datetime
    operation_id: str
    operation_request_hash: str
    previous_version_hash: str | None
    capture_kind: str = SAVED_ODOO_COMPANY_SET_KIND
    contract_version: int = 1

    def __post_init__(self) -> None:
        if (
            self.capture_kind != SAVED_ODOO_COMPANY_SET_KIND
            or type(self.contract_version) is not int
            or self.contract_version != 1
        ):
            raise MigrationFoundationError("Saved multi-company evidence is invalid")
        for name in (
            "saved_data_id",
            "project_id",
            "workspace_id",
            "data_version_id",
            "operation_id",
        ):
            require_uuid(getattr(self, name), name)
        for name in (
            "version_number",
            "configuration_revision",
            "data_version_revision",
        ):
            require_revision(getattr(self, name), name)
        for name in (
            "acceptance_request_hash",
            "source_package_hash",
            "source_scope_hash",
            "projection_hash",
            "operation_request_hash",
        ):
            require_hash(getattr(self, name), name)
        require_aware(self.captured_at, "captured_at")
        if (self.version_number == 1) != (self.previous_version_hash is None):
            raise MigrationFoundationError(
                "Saved company version predecessor is invalid"
            )
        if self.previous_version_hash is not None:
            require_hash(self.previous_version_hash, "previous_version_hash")
        validate_saved_model_coverage(self.manifest_hashes, self.row_counts)

    @property
    def content_hash(self) -> str:
        """Bind the accepted root and projection without duplicating business rows."""
        return content_hash(asdict(self))

    def require_definition(self, definition: SavedOdooDataDefinition) -> None:
        """Fence every retained version against its unchanged capture meaning."""
        configuration = SavedOdooCompanyConfiguration.from_definition(definition)
        if (
            self.saved_data_id != definition.saved_data_id
            or self.project_id != definition.project_id
            or self.configuration_revision != definition.configuration_revision
            or self.configuration_revision != 1
            or (
                self.version_number == 1
                and (
                    self.workspace_id != definition.source_workspace_id
                    or self.operation_request_hash
                    != configuration.retention_request_hash
                )
            )
            or (
                self.version_number > 1
                and self.workspace_id == definition.source_workspace_id
            )
            or tuple(model for model, _ in self.manifest_hashes)
            != tuple(model for model, _ in configuration.model_selection_hashes)
        ):
            raise MigrationFoundationError(
                "Saved company set does not own this retained version"
            )
