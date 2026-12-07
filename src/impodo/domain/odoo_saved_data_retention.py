"""Describe retained saved-version references without granting removal authority."""

from __future__ import annotations

from dataclasses import dataclass

from impodo.domain.run.models import MigrationRunState

MAX_RETENTION_RUN_DETAILS = 50


@dataclass(frozen=True, slots=True)
class SavedOdooRunReference:
    """A value-free summary of a run that uses the exact saved DataVersion."""

    run_number: int
    status: MigrationRunState
    capture_run: bool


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
