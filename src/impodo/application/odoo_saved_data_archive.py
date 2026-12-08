"""Authorize password-protected saved-data export and offline admission."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from typing import Protocol

from impodo.application.odoo_saved_archive_use import (
    ReadHolderAuthority,
    hold_saved_read,
)
from impodo.application.odoo_saved_data_service import SavedOdooDataService
from impodo.domain.odoo_saved_data import SavedOdooDataDefinition, SavedOdooDataVersion
from impodo.domain.odoo_saved_data_retention import SavedOdooVersionUseKind
from impodo.domain.project.foundation import require_uuid
from impodo.domain.shared.access import Actor, Capability


class SavedOdooDataArchivePort(Protocol):
    """Transfer exact immutable evidence without copying write authority."""

    def export_version(
        self,
        definition: SavedOdooDataDefinition,
        version: SavedOdooDataVersion,
        *,
        destination: Path,
        password: str,
        actor: Actor,
        include_profiles: bool = True,
    ) -> Path: ...

    def import_version(
        self,
        project_id: str,
        path: Path,
        *,
        password: str,
        actor: Actor,
    ) -> SavedOdooDataDefinition: ...


class OdooSavedDataArchiveService:
    """Apply project authorization before reading archives or protected rows."""

    def __init__(
        self, *, saved_data: SavedOdooDataService, backend: SavedOdooDataArchivePort,
        read_holder_authority: ReadHolderAuthority | None = None,
    ) -> None:
        self.saved_data = saved_data
        self.backend = backend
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
        include_profiles: bool = True,
    ) -> Path:
        """Download one version without contacting its original source."""

        def prepare(stack: ExitStack):
            self.saved_data.get(project_id, saved_data_id, actor=actor)
            version = self.saved_data.repository.get_version(
                project_id, saved_data_id, version_number
            )
            self.saved_data.require_saved_version_owner(version, actor=actor)
            configuration = self.saved_data.repository.get_configuration(
                project_id, saved_data_id, version.configuration_revision
            )
            holder = stack.enter_context(hold_saved_read(self.read_holder_authority))
            claims = self.saved_data.repository.acquire_version_uses(
                (version,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=actor.identity,
                read_holder=holder,
            )
            return configuration, version, claims

        with ExitStack() as stack:
            configuration, version, claims = self.saved_data.local_operation(lambda: prepare(stack))
            try:
                return self.backend.export_version(
                    configuration,
                    version,
                    destination=destination,
                    password=password,
                    actor=actor,
                    include_profiles=include_profiles,
                )
            finally:
                self.saved_data.local_operation(
                    lambda: self.saved_data.repository.release_version_uses(claims, actor=actor.identity),
                )

    def import_version(
        self,
        project_id: str,
        path: Path,
        *,
        password: str,
        actor: Actor,
    ) -> SavedOdooDataDefinition:
        """Validate a package before admitting it to the chosen project."""

        project_id = require_uuid(project_id, "project_id")

        def authorize() -> None:
            for capability in (
                Capability.PROJECT_EDIT,
                Capability.DATA_VERSION_CREATE,
                Capability.DATA_VERSION_EDIT,
                Capability.MIGRATION_RUN_CREATE,
                Capability.MIGRATION_WORKSPACE_CREATE,
                Capability.MIGRATION_WORKSPACE_EDIT,
                Capability.PROJECT_REGISTER,
                Capability.SOURCE_CONFIGURE,
                Capability.SOURCE_CAPTURE,
                Capability.SOURCE_SELECT,
                Capability.SCHEMA_DISCOVER,
                Capability.PROTECTED_EVIDENCE_MANAGE,
            ):
                self.saved_data.authorization.require(
                    actor, capability, project_id=project_id
                )

        self.saved_data.local_operation(authorize)
        return self.backend.import_version(
            project_id, path, password=password, actor=actor
        )
