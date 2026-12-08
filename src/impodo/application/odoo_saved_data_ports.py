"""Declare persistence for reusable Odoo capture definitions and versions."""

from __future__ import annotations

from typing import Protocol

from impodo.domain.odoo_saved_cleanup import (
    SavedOdooCleanupPlan,
    SavedOdooCleanupPreview,
    SavedOdooRetiredCleanupContext,
)
from impodo.domain.odoo_saved_company_data import SavedOdooCompanyDataVersion
from impodo.domain.odoo_saved_data import (
    SavedOdooCaptureOperation,
    SavedOdooDataDefinition,
    SavedOdooDataVersion,
    SavedOdooRestoreBinding,
    SavedOdooRestoreProfile,
    SavedOdooSetSummary,
)
from impodo.domain.odoo_saved_data_retention import (
    SavedOdooReadHolder,
    SavedOdooRetentionReferences,
    SavedOdooVersionRetirement,
    SavedOdooVersionUse,
    SavedOdooVersionUseKind,
)
from impodo.domain.shared.access import Actor, ActorIdentity
from impodo.domain.workspace.models import MigrationWorkspace


class SavedOdooDataRepository(Protocol):
    """Persist source definitions and atomically promote complete versions."""

    def create_definition(
        self,
        definition: SavedOdooDataDefinition,
        *,
        source_binding_hash: str | None,
    ) -> SavedOdooDataDefinition: ...

    def get_definition(
        self, project_id: str, saved_data_id: str
    ) -> SavedOdooDataDefinition: ...

    def list_definitions(
        self, project_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[SavedOdooDataDefinition, ...]: ...

    def list_set_summaries(
        self, project_id: str, *, limit: int
    ) -> tuple[SavedOdooSetSummary, ...]: ...

    def internal_capture_workspaces(
        self, project_id: str, workspace_ids: tuple[str, ...]
    ) -> frozenset[str]: ...

    def save_definition(
        self,
        definition: SavedOdooDataDefinition,
        *,
        expected_revision: int,
        source_binding_hash: str | None,
    ) -> SavedOdooDataDefinition: ...

    def rebind_source_definition(
        self,
        definition: SavedOdooDataDefinition,
        *,
        expected_revision: int,
        source_binding_hash: str,
    ) -> SavedOdooDataDefinition: ...

    def get_configuration_source_binding(
        self, project_id: str, saved_data_id: str, configuration_revision: int
    ) -> str | None: ...

    def get_configuration(
        self, project_id: str, saved_data_id: str, configuration_revision: int
    ) -> SavedOdooDataDefinition: ...

    def list_versions(
        self, project_id: str, saved_data_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[SavedOdooDataVersion, ...]: ...

    def get_version(
        self, project_id: str, saved_data_id: str, version_number: int
    ) -> SavedOdooDataVersion: ...

    def acquire_version_uses(
        self, versions: tuple[SavedOdooDataVersion | SavedOdooCompanyDataVersion, ...], *,
        kind: SavedOdooVersionUseKind, actor: ActorIdentity,
        read_holder: SavedOdooReadHolder | None = None,
    ) -> tuple[SavedOdooVersionUse, ...]: ...

    def release_version_uses(
        self, claims: tuple[SavedOdooVersionUse, ...], *, actor: ActorIdentity,
    ) -> None: ...

    def list_retired_versions(
        self, project_id: str, saved_data_id: str, *, limit: int = 100, offset: int = 0,
    ) -> tuple[int, ...]: ...

    def retired_cleanup_context(
        self, project_id: str, saved_data_id: str, version_number: int,
    ) -> SavedOdooRetiredCleanupContext: ...

    def record_retired_cleanup_plan(
        self, preview: SavedOdooCleanupPreview, *, operation_id: str, actor: ActorIdentity,
    ) -> SavedOdooCleanupPlan: ...

    def get_retired_cleanup_plan(
        self, project_id: str, saved_data_id: str, version_number: int, operation_id: str,
    ) -> SavedOdooCleanupPlan: ...

    def retention_impact_references(
        self, version: SavedOdooDataVersion
    ) -> SavedOdooRetentionReferences: ...

    def retire_version(
        self, project_id: str, saved_data_id: str, version_number: int, *,
        expected_revision: int, expected_version_hash: str, operation_id: str,
        actor: ActorIdentity,
        expected_workspace_id: str | None = None,
        capture_job_active: bool = False,
    ) -> SavedOdooVersionRetirement: ...

    def close_internal_capture(
        self, project_id: str, saved_data_id: str, version_number: int, *,
        expected_revision: int, expected_version_hash: str,
        workspace: MigrationWorkspace, expected_workspace_revision: int,
        actor: Actor,
    ) -> None: ...

    def get_version_for_operation(
        self, project_id: str, saved_data_id: str, operation_id: str
    ) -> SavedOdooDataVersion | None: ...

    def bind_capture_operation(
        self, operation: SavedOdooCaptureOperation
    ) -> SavedOdooCaptureOperation: ...

    def get_capture_operation(
        self, project_id: str, saved_data_id: str, operation_id: str
    ) -> SavedOdooCaptureOperation | None: ...

    def append_version(
        self,
        version: SavedOdooDataVersion,
        *,
        expected_revision: int,
        source_binding_hash: str | None,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooDataVersion]: ...

    def retained_data_version(self, data_version_id: str) -> bool: ...

    def bind_restore(
        self, binding: SavedOdooRestoreBinding
    ) -> SavedOdooRestoreBinding: ...

    def get_restore_binding(
        self, workspace_id: str
    ) -> SavedOdooRestoreBinding | None: ...

    def get_restore_binding_for_generation(
        self, project_id: str, saved_data_id: str, generation_id: str
    ) -> SavedOdooRestoreBinding | None: ...

    def list_restore_bindings(
        self, project_id: str, saved_data_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[SavedOdooRestoreBinding, ...]: ...

    def list_project_restore_bindings(
        self, project_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[SavedOdooRestoreBinding, ...]: ...

    def existing_restore_profile_ids(
        self, project_id: str, saved_data_id: str, profile_ids: tuple[str, ...]
    ) -> frozenset[str]: ...

    def save_imported_restore_profiles(
        self,
        definition: SavedOdooDataDefinition,
        profiles: tuple[SavedOdooRestoreProfile, ...],
    ) -> None: ...

    def save_restore_profile(
        self, profile: SavedOdooRestoreProfile, *, expected_revision: int | None
    ) -> SavedOdooRestoreProfile: ...

    def get_restore_profile(
        self, project_id: str, saved_data_id: str, profile_id: str
    ) -> SavedOdooRestoreProfile: ...

    def list_restore_profiles(
        self, project_id: str, saved_data_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[SavedOdooRestoreProfile, ...]: ...
