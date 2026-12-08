"""Expose the flat workbench command projection for one MigrationWorkspace.

Layer: domain/application boundary retained at the package root.

``WorkspaceStateService`` is called by workspace routers and persists through
the ``WorkspaceStateRepository`` port. Canonical Project values, Data version
source values, Migration run target values, and MigrationWorkspace setup state
are owned outside this projection. The concrete repository composes those
owners and keeps only current workspace-engine evidence and derived caches.

This module has no web-framework or database dependency. See
``docs/architecture/python-code-map.md``,
``docs/developer/contracts/project-lifecycle.md``,
``tests/integration/duckdb/test_workspace.py``, and
``tests/architecture/test_canonical_ownership.py``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from functools import cached_property
from typing import Literal, Protocol
from uuid import UUID, uuid4

from impodo.domain.odoo.company import OdooCompanySelection
from impodo.domain.odoo.compatibility import OdooOperation, assess_odoo_operation
from impodo.domain.odoo_capture import (
    OdooCaptureContractError,
    OdooCaptureRole,
    OdooCaptureSelection,
    require_consistent_odoo_capture_selection_set,
)
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
    database_scope_hash,
)
from impodo.domain.odoo_relationship_scope import (
    ODOO_RELATIONSHIP_SCOPE_CONTRACT_VERSION,
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_source_capture import (
    OdooSourceCaptureConfigurationError,
    validate_odoo_capture_selection_reference,
)
from impodo.domain.run.setup import OdooConnectionMode, validate_odoo_base_url
from impodo.domain.shared.access import Actor, Capability, WorkspaceAuthorizationPolicy
from impodo.domain.shared.models import target_identity_hash
from impodo.domain.workspace.contracts import OdooSchemaCatalog, SchemaOrigin
from impodo.domain.workspace.destination_matching import DestinationMatchPlan
from impodo.domain.workspace.transfer_order import TransferOrderPlan
from impodo.domain.workspace.transfer_preflight import TransferPreflightReport
from impodo.domain.workspace.transfer_review import (
    TransferReviewApproval,
    TransferReviewPackage,
)


class WorkspaceStateError(ValueError):
    """Base error for invalid mutable workspace operations."""


class WorkspaceStateNotFoundError(WorkspaceStateError):
    """Raised when workspace engine state does not exist."""


class WorkspaceStateConflictError(WorkspaceStateError):
    """Raised when a stale browser form attempts to overwrite newer data."""


class WorkspaceStateCompatibilityError(WorkspaceStateError):
    """Raised when workspace state cannot be opened by this Impodo build."""


class WorkspaceRegistrationError(WorkspaceStateError):
    """Raised when a draft is incomplete and cannot be registered."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(self.problems))


class WorkspaceStatus(StrEnum):
    """Lifecycle state of the workspace setup boundary."""

    DRAFT = "DRAFT"
    REGISTERED = "REGISTERED"
    CLOSED = "CLOSED"


class SourceMode(StrEnum):
    """Select the governed origin used to create the workspace's source data."""

    FILE = "FILE"
    ODOO = "ODOO"


class DataClassification(StrEnum):
    """Govern retention, display, and operational handling of workspace data."""

    INTERNAL = "INTERNAL"
    CONFIDENTIAL = "CONFIDENTIAL"
    RESTRICTED = "RESTRICTED"


class WorkspaceSetupStep(StrEnum):
    """Identify the setup page that owns one registration requirement."""

    FILES = "files"
    TARGET = "target"
    REVIEW = "review"


class ApprovalStatus(StrEnum):
    """Derived summary; immutable approval evidence remains authoritative."""

    NOT_STARTED = "NOT_STARTED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    APPROVED = "APPROVED"
    INVALIDATED = "INVALIDATED"


@dataclass(frozen=True, slots=True)
class SourceFile:
    """Immutable evidence for one governed source file."""

    file_id: str
    display_name: str
    stored_name: str
    size_bytes: int
    sha256: str
    received_at: datetime


@dataclass(frozen=True, slots=True)
class WorkspaceSetupRequirement:
    """Describe one unmet setup requirement and its user-facing recovery."""

    code: str
    step: WorkspaceSetupStep
    problem: str
    guidance: str


@dataclass(frozen=True, slots=True)
class WorkspaceState:
    """Project canonical owners into the retained workspace workbench.

    This flat read-and-command model serves the contained mapping engine. It is
    not an identity or aggregate root. ``MigrationProject``,
    ``MigrationWorkspace``, the DataVersion package, and ``MigrationRun`` own
    the values projected here; the workbench owns only its local evidence.
    """

    workspace_id: str
    name: str
    source_system: str
    source_mode: SourceMode = SourceMode.FILE
    data_classification: DataClassification = DataClassification.INTERNAL
    retention_days: int = 90
    odoo_connection_mode: OdooConnectionMode | None = None
    odoo_base_url: str = ""
    odoo_database: str = ""
    destination_odoo_connection_mode: OdooConnectionMode | None = None
    destination_odoo_base_url: str = ""
    destination_odoo_database: str = ""
    destination_verified_target_hash: str = ""
    destination_verified_credential_binding_hash: str = ""
    destination_verified_read_principal_hash: str = ""
    destination_verified_odoo_version: str = ""
    destination_verified_at: datetime | None = None
    destination_match_plan: DestinationMatchPlan | None = None
    transfer_order_plan: TransferOrderPlan | None = None
    transfer_review_package: TransferReviewPackage | None = None
    transfer_review_approval: TransferReviewApproval | None = None
    transfer_preflight_report: TransferPreflightReport | None = None
    intended_applications: tuple[str, ...] = ()
    intended_models: tuple[str, ...] = ()
    source_files: tuple[SourceFile, ...] = ()
    status: WorkspaceStatus = WorkspaceStatus.DRAFT
    revision: int = 1
    created_at: datetime = field(default_factory=lambda: _now())
    updated_at: datetime = field(default_factory=lambda: _now())
    registered_at: datetime | None = None
    mapping_version: str | None = None
    current_run_id: str | None = None
    approval_status: ApprovalStatus = ApprovalStatus.NOT_STARTED
    odoo_company: OdooCompanySelection | None = None
    destination_company: OdooCompanySelection | None = None
    saved_restore_generation_id: str | None = None
    transfer_evidence_recovery_step: Literal[
        "destination-matching", "transfer-review"
    ] | None = None
    source_database_binding: OdooDatabaseBinding | None = None
    source_database_generation_hash: str = ""
    destination_database_binding: OdooDatabaseBinding | None = None
    destination_database_generation_hash: str = ""
    saved_restore_database_reset_admitted: bool = False

    @property
    def source_database_binding_current(self) -> bool:
        """Whether a reviewed live source still names its admitted database."""

        binding = self.source_database_binding
        return bool(
            binding is not None
            and binding.workspace_id == self.workspace_id
            and binding.role is OdooDatabaseBindingRole.SOURCE
            and self.odoo_base_url
            and self.odoo_database
            and binding.scope_hash == database_scope_hash(self.odoo_base_url, self.odoo_database)
            and binding.generation_hash == self.source_database_generation_hash
        )

    @property
    def destination_database_binding_current(self) -> bool:
        """Whether transfer authority belongs to the current declared database."""

        binding = self.destination_database_binding
        return bool(
            binding is not None
            and binding.workspace_id == self.workspace_id
            and binding.role is OdooDatabaseBindingRole.DESTINATION
            and self.destination_odoo_base_url
            and self.destination_odoo_database
            and binding.scope_hash == database_scope_hash(
                self.destination_odoo_base_url, self.destination_odoo_database
            )
            and binding.generation_hash == self.destination_database_generation_hash
        )

    @property
    def odoo_operation_context(self) -> dict[str, object]:
        """Project the run-owned company into this target's closed API context."""
        if self.odoo_company is not None and self.odoo_company.target_hash != target_identity_hash(
            connection_mode=self.odoo_connection_mode.value if self.odoo_connection_mode else "",
            base_url=self.odoo_base_url, database=self.odoo_database,
        ):
            raise WorkspaceStateError("The saved Odoo company belongs to another target")
        return self.odoo_company.context if self.odoo_company is not None else {}

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_mode", SourceMode(self.source_mode))
        if self.transfer_evidence_recovery_step not in {
            None, "destination-matching", "transfer-review"
        }:
            raise WorkspaceStateError("The transfer evidence recovery step is invalid")
        if self.saved_restore_generation_id is not None:
            try:
                UUID(self.saved_restore_generation_id)
            except (ValueError, TypeError, AttributeError) as error:
                raise WorkspaceStateError("The saved restore generation is invalid") from error
        if self.destination_odoo_connection_mode is not None:
            object.__setattr__(
                self,
                "destination_odoo_connection_mode",
                OdooConnectionMode(self.destination_odoo_connection_mode),
            )
        object.__setattr__(
            self,
            "approval_status",
            ApprovalStatus(self.approval_status),
        )

    @property
    def destination_configured(self) -> bool:
        """Whether a separate Odoo destination identity is configured."""

        return bool(
            self.destination_odoo_connection_mode
            and self.destination_odoo_base_url
            and self.destination_odoo_database
        )

    @property
    def destination_verified(self) -> bool:
        """Whether current destination details match durable read evidence."""

        return bool(
            self.destination_configured
            and self.destination_database_binding_current
            and (not transfer_destination_matches_source(self) or self.saved_restore_database_reset_admitted)
            and self.destination_verified_target_hash
            == transfer_destination_identity_hash(self)
            and self.destination_verified_credential_binding_hash
            and self.destination_verified_read_principal_hash
            and assess_odoo_operation(
                self.destination_verified_odoo_version, OdooOperation.CONNECT,
            ).allowed
            and self.destination_verified_at is not None
        )

    def destination_match_current(
        self,
        *,
        source_selection_hash: str,
        source_schema_hash: str,
    ) -> bool:
        """Whether destination-matching evidence matches every upstream binding."""
        return self.destination_verified and TransferEvidenceChecks(
            self, source_selection_hash, source_schema_hash, _now(),
        ).destination_match_current

    def destination_match_ready(
        self,
        *,
        source_selection_hash: str,
        source_schema_hash: str,
    ) -> bool:
        """Whether current destination-matching evidence has no blockers."""
        return self.destination_verified and TransferEvidenceChecks(
            self, source_selection_hash, source_schema_hash, _now(),
        ).destination_match_ready

    def transfer_order_current(
        self,
        *,
        source_selection_hash: str,
        source_schema_hash: str,
    ) -> bool:
        """Whether transfer order is bound to the current matching decision."""
        return self.destination_verified and TransferEvidenceChecks(
            self, source_selection_hash, source_schema_hash, _now(),
        ).transfer_order_current

    def transfer_order_ready(
        self,
        *,
        source_selection_hash: str,
        source_schema_hash: str,
    ) -> bool:
        """Whether current transfer-order evidence has no dependency blockers."""
        return self.destination_verified and TransferEvidenceChecks(
            self, source_selection_hash, source_schema_hash, _now(),
        ).transfer_order_ready

    def transfer_review_current(
        self,
        *,
        source_selection_hash: str,
        source_schema_hash: str,
    ) -> bool:
        """Whether transfer review is bound to the current matching and order."""
        return self.destination_verified and TransferEvidenceChecks(
            self, source_selection_hash, source_schema_hash, _now(),
        ).transfer_review_current

    def transfer_review_approved(
        self,
        *,
        source_selection_hash: str,
        source_schema_hash: str,
    ) -> bool:
        """Whether a current transfer package has exact export-plan approval."""
        return self.destination_verified and TransferEvidenceChecks(
            self, source_selection_hash, source_schema_hash, _now(),
        ).transfer_review_approved

    def transfer_preflight_current(
        self,
        *,
        source_selection_hash: str,
        source_schema_hash: str,
    ) -> bool:
        """Whether preflight evidence checks the exact current approval."""
        return self.destination_verified and TransferEvidenceChecks(
            self, source_selection_hash, source_schema_hash, _now(),
        ).transfer_preflight_current

    def transfer_preflight_ready(
        self,
        *,
        source_selection_hash: str,
        source_schema_hash: str,
    ) -> bool:
        """Whether current preflight evidence found no destination drift."""
        return self.destination_verified and TransferEvidenceChecks(
            self, source_selection_hash, source_schema_hash, _now(),
        ).transfer_preflight_ready


@dataclass(frozen=True)
class TransferEvidenceChecks:
    """Check the saved transfer chain. Callers separately verify the live destination."""

    workspace: WorkspaceState
    source_selection_hash: str
    source_schema_hash: str
    at: datetime

    @cached_property
    def destination_match_current(self) -> bool:
        """Whether destination-matching evidence matches every upstream binding."""
        workspace = self.workspace
        plan = workspace.destination_match_plan
        return bool(
            plan is not None
            and plan.workspace_id == workspace.workspace_id
            and plan.source_selection_hash == self.source_selection_hash
            and plan.source_schema_hash == self.source_schema_hash
            and plan.destination_target_hash
            == transfer_destination_identity_hash(workspace)
            and plan.destination_credential_binding_hash
            == workspace.destination_verified_credential_binding_hash
            and plan.destination_read_principal_hash
            == workspace.destination_verified_read_principal_hash
            and workspace.destination_verified_at is not None
            and plan.recorded_at >= workspace.destination_verified_at
        )

    @cached_property
    def destination_match_ready(self) -> bool:
        """Whether current destination-matching evidence has no blockers."""
        workspace = self.workspace
        return bool(
            self.destination_match_current
            and workspace.destination_match_plan is not None
            and workspace.destination_match_plan.ready
            and workspace.destination_match_plan.create_field_defaults_complete
            and all(
                not item.write_blocking_reasons
                for item in workspace.destination_match_plan.model_matches
                if item.destination_create_key_count
            )
        )

    @cached_property
    def transfer_order_current(self) -> bool:
        """Whether transfer order is bound to the current matching decision."""
        workspace = self.workspace
        plan = workspace.transfer_order_plan
        match_plan = workspace.destination_match_plan
        return bool(
            self.destination_match_ready
            and plan is not None
            and match_plan is not None
            and plan.workspace_id == workspace.workspace_id
            and plan.destination_match_plan_hash == match_plan.content_hash
            and plan.source_selection_hash == self.source_selection_hash
            and plan.source_schema_hash == self.source_schema_hash
            and plan.destination_target_hash
            == transfer_destination_identity_hash(workspace)
            and plan.recorded_at >= match_plan.recorded_at
        )

    @cached_property
    def transfer_order_ready(self) -> bool:
        """Whether current transfer-order evidence has no dependency blockers."""
        workspace = self.workspace
        return bool(
            self.transfer_order_current
            and workspace.transfer_order_plan is not None
            and workspace.transfer_order_plan.ready
        )

    @cached_property
    def transfer_review_current(self) -> bool:
        """Whether transfer review is bound to the current matching and order."""
        workspace = self.workspace
        package = workspace.transfer_review_package
        match_plan = workspace.destination_match_plan
        order_plan = workspace.transfer_order_plan
        return bool(
            self.transfer_order_ready
            and package is not None
            and match_plan is not None
            and order_plan is not None
            and package.workspace_id == workspace.workspace_id
            and package.source_selection_hash == self.source_selection_hash
            and package.source_schema_hash == self.source_schema_hash
            and package.destination_match_plan_hash == match_plan.content_hash
            and package.transfer_order_plan_hash == order_plan.content_hash
            and package.destination_target_hash
            == transfer_destination_identity_hash(workspace)
            and package.export_plan.frozen_at >= order_plan.recorded_at
        )

    @cached_property
    def transfer_review_approved(self) -> bool:
        """Whether a current transfer package has exact export-plan approval."""
        workspace = self.workspace
        package = workspace.transfer_review_package
        approval = workspace.transfer_review_approval
        return bool(
            self.transfer_review_current
            and package is not None
            and approval is not None
            and approval.authorizes(package, at=self.at)
        )

    @cached_property
    def transfer_preflight_current(self) -> bool:
        """Whether preflight evidence checks the exact current approval."""
        workspace = self.workspace
        report = workspace.transfer_preflight_report
        package = workspace.transfer_review_package
        approval = workspace.transfer_review_approval
        match_plan = workspace.destination_match_plan
        return bool(
            self.transfer_review_approved
            and report is not None
            and package is not None
            and approval is not None
            and match_plan is not None
            and report.workspace_id == workspace.workspace_id
            and report.review_package_hash == package.content_hash
            and report.review_approval_hash == approval.content_hash
            and report.approved_match_plan_hash == match_plan.content_hash
            and report.source_selection_hash == self.source_selection_hash
            and report.source_schema_hash == self.source_schema_hash
            and report.destination_target_hash
            == transfer_destination_identity_hash(workspace)
            and report.destination_credential_binding_hash
            == workspace.destination_verified_credential_binding_hash
            and report.destination_read_principal_hash
            == workspace.destination_verified_read_principal_hash
            and report.recorded_at >= approval.approved_at
        )

    @cached_property
    def transfer_preflight_ready(self) -> bool:
        """Whether current preflight evidence found no destination drift."""
        workspace = self.workspace
        return bool(
            self.transfer_preflight_current
            and workspace.transfer_preflight_report is not None
            and workspace.transfer_preflight_report.ready
        )


class WorkspaceStateRepository(Protocol):
    """Persistence port used by the workspace-state service."""

    def can_restore_to_declared_database(
        self, workspace_id: str, *, base_url: str, database: str,
    ) -> bool:
        """Prove a fresh destination declaration postdates retained source data."""
        ...

    def initialize_workbench(
        self,
        workspace: WorkspaceState,
        *,
        actor: Actor,
    ) -> None:
        """Persist engine state for an existing MigrationWorkspace."""
        ...

    def get(self, workspace_id: str) -> WorkspaceState:
        """Return the complete current aggregate or raise ``WorkspaceStateNotFoundError``."""
        ...

    def unused_capture_revision(self, workspace_id: str) -> int:
        """Return a capture-only engine revision, rejecting durable authoring evidence."""
        ...

    def assert_workspace_mutable(self, workspace_id: str) -> None:
        """Reject mutation when Recipe/DataVersion lifecycle seals the workspace."""
        ...

    def get_current_odoo_relationship_scope(
        self,
        workspace_id: str,
    ) -> OdooRelationshipScope | None:
        """Return the current field-level Odoo relationship decisions."""
        ...

    def save(
        self,
        workspace: WorkspaceState,
        *,
        expected_revision: int,
        event_type: str,
        event_detail: str,
        actor: Actor,
    ) -> None:
        """Atomically save one optimistic lifecycle change and its audit event."""
        ...

    def add_source_file(
        self,
        workspace: WorkspaceState,
        source_file: SourceFile,
        *,
        expected_revision: int,
        actor: Actor,
    ) -> None:
        """Attach immutable file evidence and invalidate affected current runs."""
        ...

    def remove_source_file(
        self,
        workspace: WorkspaceState,
        source_file: SourceFile,
        *,
        expected_revision: int,
        actor: Actor,
    ) -> None:
        """Remove one unfrozen source and its file-scoped review evidence."""
        ...

    def update_schema_scope(
        self,
        workspace: WorkspaceState,
        *,
        expected_revision: int,
        actor: Actor,
        relationship_scope: OdooRelationshipScope | None = None,
        schema_catalog: OdooSchemaCatalog | None = None,
        capture_selections: Sequence[OdooCaptureSelection] | None = None,
        verify_relationship_scope: bool = False,
        expected_relationship_scope_content_hash: str | None = None,
        expected_capture_refresh: tuple[str, tuple[str, ...]] | None = None,
        expected_model_catalog_content_hash: str | None = None,
    ) -> None:
        """Atomically replace Odoo scope and optional prepared capture evidence."""
        ...

    def record_credential_event(
        self,
        workspace_id: str,
        *,
        event_type: str,
        detail: str,
        actor: Actor,
    ) -> None:
        """Append one non-secret target-credential lifecycle event."""

        ...

    def record_credential_removal_receipt(
        self,
        *,
        receipt_hash: str,
        workspace_id: str,
        role: str,
        reason: str,
        connection_target_hash: str,
        credential_binding_hash: str | None,
        storage_class: str,
        removed_at: datetime,
        actor: Actor,
    ) -> None:
        """Persist a non-secret removal receipt outside workspace evidence."""

        ...


class WorkspaceStateService:
    """Provide the retained workbench commands independently of HTTP and DuckDB.

    Every mutation requires an actor capability and an optimistic workbench
    revision where applicable. Registration advances the canonical
    MigrationWorkspace setup root. The permitted Odoo model scope remains
    changeable after registration because it is a separate mapping decision.
    """

    def __init__(
        self,
        repository: WorkspaceStateRepository,
        authorization: WorkspaceAuthorizationPolicy,
    ) -> None:
        self.repository = repository
        self.authorization = authorization

    def provision_migration_workspace(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        name: str,
        source_system: str,
        source_mode: str | SourceMode,
        data_classification: str | DataClassification,
        retention_days: int,
    ) -> WorkspaceState:
        """Initialize mapping state for an existing clean MigrationWorkspace."""

        workspace_id = _canonical_workspace_id(workspace_id)
        self.authorization.require(
            actor,
            Capability.MIGRATION_WORKSPACE_CREATE,
            workspace_id=workspace_id,
        )
        try:
            parsed_mode = SourceMode(source_mode)
            classification = DataClassification(data_classification)
        except ValueError as error:
            raise WorkspaceStateError("MigrationWorkspace setup values are invalid") from error
        if not 1 <= retention_days <= 3650:
            raise WorkspaceStateError("Retention must be between 1 and 3650 days")
        now = _now()
        workspace = WorkspaceState(
            workspace_id=workspace_id,
            name=_required_text(name, "Workspace name"),
            source_system=_required_text(source_system, "Source system"),
            source_mode=parsed_mode,
            data_classification=classification,
            retention_days=retention_days,
            created_at=now,
            updated_at=now,
        )
        self.repository.initialize_workbench(workspace, actor=actor)
        return workspace

    def update_target(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        odoo_connection_mode: str,
        odoo_base_url: str,
        odoo_database: str,
        intended_applications: Sequence[str],
        intended_models: Sequence[str] | None = None,
    ) -> WorkspaceState:
        """Replace the draft target identity and application/model context.

        Concrete persistence invalidates current schema, mapping, and staging
        evidence when the saved target identity or scope actually changes.
        """

        workspace = self._target_editable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        updated = self._updated_target(
            workspace,
            odoo_connection_mode=odoo_connection_mode,
            odoo_base_url=odoo_base_url,
            odoo_database=odoo_database,
            intended_applications=intended_applications,
            intended_models=intended_models,
        )
        return self._save(
            updated,
            workspace,
            "WORKSPACE_TARGET_UPDATED",
            actor=actor,
        )

    def select_odoo_company(
        self, workspace_id: str, *, actor: Actor, expected_revision: int,
        selection: OdooCompanySelection,
    ) -> WorkspaceState:
        """Confirm a verified target company while preserving source and mapping rules."""
        workspace = self._target_editable(workspace_id, expected_revision, actor=actor)
        if workspace.odoo_connection_mode is None:
            raise WorkspaceStateError("Choose a company for the configured Odoo target")
        expected_target = transfer_destination_identity_hash(workspace) if workspace.source_mode is SourceMode.ODOO else target_identity_hash(
            connection_mode=workspace.odoo_connection_mode.value,
            base_url=workspace.odoo_base_url, database=workspace.odoo_database,
        )
        if selection.target_hash != expected_target:
            raise WorkspaceStateError("The company belongs to another Odoo target")
        if workspace.source_mode is SourceMode.ODOO:
            if selection == workspace.destination_company:
                return workspace
            return self._save(replace(workspace, destination_company=selection,
                destination_verified_target_hash="", destination_verified_credential_binding_hash="",
                destination_verified_read_principal_hash="", destination_verified_odoo_version="",
                destination_verified_at=None, destination_match_plan=None, transfer_order_plan=None,
                transfer_review_package=None, transfer_review_approval=None, transfer_preflight_report=None),
                workspace, "WORKSPACE_COMPANY_UPDATED", actor=actor)
        if selection == workspace.odoo_company:
            return workspace
        return self._save(replace(workspace, odoo_company=selection), workspace,
                          "WORKSPACE_COMPANY_UPDATED", actor=actor)

    def target_update_changes(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        odoo_connection_mode: str,
        odoo_base_url: str,
        odoo_database: str,
        intended_applications: Sequence[str],
        intended_models: Sequence[str] | None = None,
    ) -> bool:
        """Validate a target form and report whether it changes saved scope.

        Frozen Odoo-source workspaces use this read-only decision before
        creating a successor DataVersion.  Keeping normalization here ensures
        the decision and the later persisted update use the same contract.
        """

        workspace = self._target_editable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        return self._updated_target(
            workspace,
            odoo_connection_mode=odoo_connection_mode,
            odoo_base_url=odoo_base_url,
            odoo_database=odoo_database,
            intended_applications=intended_applications,
            intended_models=intended_models,
        ) != workspace

    @staticmethod
    def _updated_target(
        workspace: WorkspaceState,
        *,
        odoo_connection_mode: str,
        odoo_base_url: str,
        odoo_database: str,
        intended_applications: Sequence[str],
        intended_models: Sequence[str] | None,
    ) -> WorkspaceState:
        """Return one normalized target candidate without persisting it."""

        try:
            connection_mode = OdooConnectionMode(odoo_connection_mode)
        except ValueError as error:
            raise WorkspaceStateError("Choose Local Odoo or Remote Odoo") from error
        try:
            base_url = validate_odoo_base_url(odoo_base_url, connection_mode)
        except ValueError as error:
            raise WorkspaceStateError(str(error)) from error
        database = _optional_text(odoo_database, "Odoo database")
        return replace(
            workspace,
            odoo_connection_mode=connection_mode,
            odoo_base_url=base_url,
            odoo_database=database,
            odoo_company=(workspace.odoo_company if (
                workspace.odoo_connection_mode == connection_mode
                and workspace.odoo_base_url == base_url and workspace.odoo_database == database
            ) else None),
            intended_applications=_clean_choices(intended_applications),
            intended_models=(
                _clean_choices(intended_models)
                if intended_models is not None
                else workspace.intended_models
            ),
        )

    def configure_transfer_destination(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        odoo_connection_mode: str,
        odoo_base_url: str,
        odoo_database: str,
    ) -> WorkspaceState:
        """Save a destination without replacing the Odoo source identity."""

        workspace = self._target_editable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        updated = configure_transfer_destination_state(
            workspace,
            odoo_connection_mode=odoo_connection_mode,
            odoo_base_url=odoo_base_url,
            odoo_database=odoo_database,
            can_restore_to_declared_database=lambda base_url, database: self.repository.can_restore_to_declared_database(
                workspace_id, base_url=base_url, database=database,
            ),
        )
        return self._save(
            updated,
            workspace,
            "WORKSPACE_TRANSFER_DESTINATION_UPDATED",
            actor=actor,
            detail=f"target={transfer_destination_identity_hash(updated)}",
        )

    def verify_transfer_destination(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        target_hash: str,
        credential_binding_hash: str,
        read_principal_hash: str,
        odoo_version: str,
    ) -> WorkspaceState:
        """Bind successful read-only evidence to the configured destination."""

        workspace = self._target_editable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        updated = verify_transfer_destination_state(
            workspace,
            target_hash=target_hash,
            credential_binding_hash=credential_binding_hash,
            read_principal_hash=read_principal_hash,
            odoo_version=odoo_version,
        )
        return self._save(
            updated,
            workspace,
            "WORKSPACE_TRANSFER_DESTINATION_VERIFIED",
            actor=actor,
            detail=f"target={target_hash}",
        )

    def save_destination_match_plan(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        plan: DestinationMatchPlan,
    ) -> WorkspaceState:
        """Publish current matching evidence after its bounded destination read."""

        workspace = self._target_editable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        if not workspace.destination_verified:
            raise WorkspaceStateError("Verify the destination Odoo connection first")
        if plan.workspace_id != workspace.workspace_id:
            raise WorkspaceStateError("Destination matching changed workspace identity")
        if plan.create_field_evidence is not None or (
            plan.create_field_decisions
            and plan.protected_create_field_artifact_hash is None
        ):
            raise WorkspaceStateError(
                "Protect the exact destination defaults before saving matching"
            )
        if (
            plan.destination_target_hash
            != transfer_destination_identity_hash(workspace)
            or plan.destination_credential_binding_hash
            != workspace.destination_verified_credential_binding_hash
            or plan.destination_read_principal_hash
            != workspace.destination_verified_read_principal_hash
        ):
            raise WorkspaceStateError(
                "Destination matching does not match the verified destination"
            )
        updated = replace(
            workspace,
            destination_match_plan=plan,
            transfer_order_plan=None,
            transfer_review_package=None,
            transfer_review_approval=None,
            transfer_preflight_report=None,
        )
        return self._save(
            updated,
            workspace,
            "WORKSPACE_DESTINATION_MATCH_CHECKED",
            actor=actor,
            detail=(
                f"plan={plan.content_hash}; models={len(plan.model_matches)}; "
                f"ready={'yes' if plan.ready else 'no'}; "
                f"create_defaults={len(plan.create_field_decisions)}; "
                f"pending_defaults={len(plan.pending_create_field_decisions)}"
            ),
        )

    def save_transfer_order_plan(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        plan: TransferOrderPlan,
    ) -> WorkspaceState:
        """Publish transfer ordering derived from current matching evidence."""

        workspace = self._target_editable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        match_plan = workspace.destination_match_plan
        if (
            match_plan is None
            or not workspace.destination_match_ready(
                source_selection_hash=plan.source_selection_hash,
                source_schema_hash=plan.source_schema_hash,
            )
            or plan.workspace_id != workspace.workspace_id
            or plan.destination_match_plan_hash != match_plan.content_hash
            or plan.source_selection_hash != match_plan.source_selection_hash
            or plan.source_schema_hash != match_plan.source_schema_hash
            or plan.destination_target_hash != match_plan.destination_target_hash
        ):
            raise WorkspaceStateError(
                "Transfer order does not match current destination matching"
            )
        updated = replace(
            workspace,
            transfer_order_plan=plan,
            transfer_review_package=None,
            transfer_review_approval=None,
            transfer_preflight_report=None,
        )
        return self._save(
            updated,
            workspace,
            "WORKSPACE_TRANSFER_ORDER_PLANNED",
            actor=actor,
            detail=(
                f"plan={plan.content_hash}; waves={len(plan.waves)}; "
                f"deferred={plan.deferred_dependency_count}; "
                f"ready={'yes' if plan.ready else 'no'}"
            ),
        )

    def save_transfer_review_package(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        package: TransferReviewPackage,
    ) -> WorkspaceState:
        """Freeze transfer-review scope and controls without authorizing a write."""

        workspace = self._target_editable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        match_plan = workspace.destination_match_plan
        order_plan = workspace.transfer_order_plan
        if (
            match_plan is None
            or order_plan is None
            or not workspace.transfer_order_ready(
                source_selection_hash=package.source_selection_hash,
                source_schema_hash=package.source_schema_hash,
            )
            or package.workspace_id != workspace.workspace_id
            or package.destination_match_plan_hash != match_plan.content_hash
            or package.transfer_order_plan_hash != order_plan.content_hash
            or package.destination_target_hash != match_plan.destination_target_hash
            or package.built_by != actor.identity
        ):
            raise WorkspaceStateError(
                "Transfer review does not match the current transfer order"
            )
        updated = replace(
            workspace,
            transfer_review_package=package,
            transfer_review_approval=None,
            transfer_preflight_report=None,
        )
        return self._save(
            updated,
            workspace,
            "WORKSPACE_TRANSFER_REVIEW_FROZEN",
            actor=actor,
            detail=(
                f"package={package.content_hash}; "
                f"records={package.totals.source_record_count}; "
                f"create={package.totals.destination_create_record_count}; "
                f"reuse={package.totals.destination_existing_record_count}"
            ),
        )

    def approve_transfer_review(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        approval: TransferReviewApproval,
    ) -> WorkspaceState:
        """Approve one exact current transfer package without Odoo writes."""

        workspace = self._transfer_review_approvable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        package = workspace.transfer_review_package
        if (
            package is None
            or approval.workspace_id != workspace.workspace_id
            or approval.approved_by != actor.identity
            or not workspace.transfer_review_current(
                source_selection_hash=package.source_selection_hash,
                source_schema_hash=package.source_schema_hash,
            )
            or not approval.authorizes(package, at=approval.approved_at)
        ):
            raise WorkspaceStateError(
                "Transfer approval does not match the current review package"
            )
        updated = replace(
            workspace,
            transfer_review_approval=approval,
            transfer_preflight_report=None,
        )
        return self._save(
            updated,
            workspace,
            "WORKSPACE_TRANSFER_REVIEW_APPROVED",
            actor=actor,
            detail=(
                f"package={package.content_hash}; "
                f"approval={approval.content_hash}"
            ),
        )

    def save_transfer_preflight_report(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        report: TransferPreflightReport,
    ) -> WorkspaceState:
        """Publish read-only preflight evidence without authorizing a write."""

        workspace = self._target_editable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        package = workspace.transfer_review_package
        approval = workspace.transfer_review_approval
        match_plan = workspace.destination_match_plan
        if (
            package is None
            or approval is None
            or match_plan is None
            or not workspace.transfer_review_approved(
                source_selection_hash=report.source_selection_hash,
                source_schema_hash=report.source_schema_hash,
            )
            or report.workspace_id != workspace.workspace_id
            or report.review_package_hash != package.content_hash
            or report.review_approval_hash != approval.content_hash
            or report.approved_match_plan_hash != match_plan.content_hash
            or report.destination_target_hash != match_plan.destination_target_hash
            or report.destination_credential_binding_hash
            != match_plan.destination_credential_binding_hash
            or report.destination_read_principal_hash
            != match_plan.destination_read_principal_hash
            or report.recorded_by != actor.identity
        ):
            raise WorkspaceStateError(
                "Destination preflight does not match the current approved transfer"
            )
        blocker_count = (
            len(report.blocker_codes)
            + sum(len(item.blocker_codes) for item in report.datasets)
            + sum(len(item.blocker_codes) for item in report.relationships)
        )
        updated = replace(workspace, transfer_preflight_report=report)
        return self._save(
            updated,
            workspace,
            "WORKSPACE_TRANSFER_PREFLIGHT_CHECKED",
            actor=actor,
            detail=(
                f"report={report.content_hash}; "
                f"ready={'yes' if report.ready else 'no'}; "
                f"blockers={blocker_count}"
            ),
        )

    def _transfer_review_approvable(
        self,
        workspace_id: str,
        expected_revision: int,
        *,
        actor: Actor,
    ) -> WorkspaceState:
        _canonical_workspace_id(workspace_id)
        self.authorization.require(
            actor,
            Capability.EXPORT_PLAN_APPROVE,
            workspace_id=workspace_id,
        )
        workspace = self.repository.get(workspace_id)
        self.repository.assert_workspace_mutable(workspace.workspace_id)
        if workspace.revision != expected_revision:
            raise WorkspaceStateConflictError(
                "The workspace changed in another request; reload before continuing"
            )
        if workspace.status is WorkspaceStatus.CLOSED:
            raise WorkspaceStateError("Closed workspaces cannot be edited")
        return workspace

    def _target_editable(
        self,
        workspace_id: str,
        expected_revision: int,
        *,
        actor: Actor,
    ) -> WorkspaceState:
        """Allow target setup after source registration.

        File-source workspaces intentionally defer their Odoo destination until the
        Odoo-data stage.  Concrete persistence already invalidates target-bound
        schema, mapping, and staging evidence when the identity changes.
        """

        _canonical_workspace_id(workspace_id)
        self.authorization.require(
            actor,
            Capability.PROJECT_EDIT,
            workspace_id=workspace_id,
        )
        workspace = self.repository.get(workspace_id)
        self.repository.assert_workspace_mutable(workspace.workspace_id)
        if workspace.revision != expected_revision:
            raise WorkspaceStateConflictError(
                "The workspace changed in another request; reload before continuing"
            )
        if workspace.status is WorkspaceStatus.CLOSED:
            raise WorkspaceStateError("Closed workspaces cannot be edited")
        return workspace

    def update_schema_scope(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        permitted_models: Sequence[str],
        relationship_decisions: Sequence[
            OdooRelationshipScopeDecision
        ] | None = None,
        relationship_root_models: Sequence[str] | None = None,
        relationship_explicit_actions: Sequence[
            tuple[str, OdooRelationshipCaptureAction | str]
        ] | None = None,
        schema_catalog: OdooSchemaCatalog | None = None,
        capture_selections: Sequence[OdooCaptureSelection] | None = None,
        expected_model_catalog_content_hash: str | None = None,
        expected_capture_refresh: tuple[str, tuple[str, ...]] | None = None,
    ) -> WorkspaceState:
        """Set the exact Odoo models that schema discovery may read and map.

        This deliberately remains available after workspace registration. It is
        a schema-discovery decision, rather than a change to the registered
        Odoo target or the workspace's business context.
        """

        _canonical_workspace_id(workspace_id)
        self.authorization.require(
            actor,
            Capability.SCHEMA_DISCOVER,
            workspace_id=workspace_id,
        )
        workspace = self.repository.get(workspace_id)
        self.repository.assert_workspace_mutable(workspace.workspace_id)
        if workspace.revision != expected_revision:
            raise WorkspaceStateConflictError(
                "The workspace changed in another request; reload before continuing"
            )
        if workspace.status is not WorkspaceStatus.REGISTERED:
            raise WorkspaceStateError(
                "Register the workspace before setting its permitted model scope"
            )
        models = _clean_choices(permitted_models)
        if not models:
            raise WorkspaceStateError("Add at least one permitted technical Odoo model")
        try:
            prepared_selections = (
                None
                if capture_selections is None
                else require_consistent_odoo_capture_selection_set(
                    tuple(capture_selections)
                )
            )
        except OdooCaptureContractError as error:
            raise WorkspaceStateError(str(error)) from error
        publishing_capture = prepared_selections is not None
        relationship_scope: OdooRelationshipScope | None = None
        current_scope: OdooRelationshipScope | None = None
        relationship_scope_changed = False
        if relationship_decisions is None and relationship_explicit_actions is not None:
            raise WorkspaceStateError(
                "Odoo relationship overrides require relationship decisions"
            )
        if relationship_decisions is not None:
            decisions = tuple(
                sorted(
                    relationship_decisions,
                    key=lambda item: (
                        item.source_model,
                        item.field_name,
                        item.relation_model,
                    ),
                )
            )
            current_scope = self.repository.get_current_odoo_relationship_scope(
                workspace_id
            )
            roots = tuple(
                sorted(
                    _clean_choices(
                        relationship_root_models
                        if relationship_root_models is not None
                        else (
                            current_scope.root_models
                            if current_scope is not None
                            else ()
                        )
                    )
                )
            )
            explicit_actions = tuple(
                sorted(
                    (
                        (
                            str(model),
                            OdooRelationshipCaptureAction(action),
                        )
                        for model, action in (
                            relationship_explicit_actions
                            if relationship_explicit_actions is not None
                            else (
                                current_scope.explicit_actions_by_model
                                if current_scope is not None
                                and current_scope.contract_version >= 6
                                else ()
                            )
                        )
                    ),
                    key=lambda item: item[0],
                )
            )
            relationship_scope_changed = bool(
                current_scope is None
                or current_scope.decisions != decisions
                or current_scope.root_models != roots
                or current_scope.explicit_actions_by_model != explicit_actions
                or current_scope.contract_version
                != ODOO_RELATIONSHIP_SCOPE_CONTRACT_VERSION
            )
            if relationship_scope_changed:
                relationship_scope = OdooRelationshipScope.create(
                    scope_id=(
                        current_scope.scope_id
                        if current_scope is not None
                        else str(uuid4())
                    ),
                    version=(
                        current_scope.version + 1
                        if current_scope is not None
                        else 1
                    ),
                    decisions=decisions,
                    root_models=roots,
                    explicit_actions_by_model=explicit_actions,
                    recorded_at=_now(),
                    recorded_by=actor.identity.display_name,
                )
            else:
                relationship_scope = current_scope
        if publishing_capture and relationship_decisions is None:
            raise WorkspaceStateError(
                "Prepared Odoo capture plans require reviewed relationship decisions"
            )
        if (
            models == workspace.intended_models
            and not relationship_scope_changed
            and schema_catalog is None
            and not publishing_capture
        ):
            return workspace
        updated = replace(
            workspace,
            intended_models=models,
            mapping_version=None,
            approval_status=(
                ApprovalStatus.INVALIDATED
                if workspace.mapping_version
                else workspace.approval_status
            ),
        )
        saved = replace(
            updated,
            revision=workspace.revision + 1,
            updated_at=_now(),
        )
        if schema_catalog is not None:
            catalog_models = tuple(
                sorted(model.name for model in schema_catalog.models)
            )
            if (
                schema_catalog.workspace_id != workspace_id
                or catalog_models != tuple(sorted(models))
                or schema_catalog.connection_target_hash
                != target_identity_hash(
                    connection_mode=(
                        saved.odoo_connection_mode.value
                        if saved.odoo_connection_mode is not None
                        else ""
                    ),
                    base_url=saved.odoo_base_url,
                    database=saved.odoo_database,
                )
                or schema_catalog.origin is not SchemaOrigin.LIVE_API
                or schema_catalog.pending_refresh is not None
            ):
                raise WorkspaceStateError(
                    "Prepared Odoo schema does not match the new model scope"
                )
            if expected_model_catalog_content_hash is None:
                raise WorkspaceStateError(
                    "Prepared Odoo schema requires current model discovery evidence"
                )
            if re.fullmatch(
                r"sha256:[0-9a-f]{64}",
                expected_model_catalog_content_hash,
            ) is None:
                raise WorkspaceStateError(
                    "Prepared Odoo model discovery evidence is invalid"
                )
        if publishing_capture:
            if workspace.source_mode is not SourceMode.ODOO:
                raise WorkspaceStateError(
                    "Only Odoo-source workspaces can publish Odoo capture plans"
                )
            if schema_catalog is None or relationship_scope is None:
                raise WorkspaceStateError(
                    "Prepared Odoo capture plans require schema and "
                    "relationship evidence"
                )
            if not prepared_selections:
                raise WorkspaceStateError(
                    "Prepared Odoo capture plans require at least one selection"
                )
            selection_models = tuple(item.model for item in prepared_selections)
            if not set(selection_models).issubset(models) or (
                expected_capture_refresh is None
                and selection_models != tuple(sorted(models))
            ):
                raise WorkspaceStateError(
                    "Prepared Odoo capture plans do not cover the new model scope"
                )
            if (
                len({item.selection_id for item in prepared_selections})
                != len(prepared_selections)
                or len({item.content_hash for item in prepared_selections})
                != len(prepared_selections)
            ):
                raise WorkspaceStateError(
                    "Prepared Odoo capture plans must have unique identities"
                )
            root_models = frozenset(relationship_scope.root_models)
            for selection in prepared_selections:
                expected_role = (
                    OdooCaptureRole.ROOT
                    if selection.model in root_models
                    else OdooCaptureRole.LINKED_ONLY
                )
                if selection.capture_role is not expected_role:
                    raise WorkspaceStateError(
                        "Prepared Odoo capture roles do not match the "
                        "relationship scope"
                    )
                try:
                    validate_odoo_capture_selection_reference(
                        selection,
                        schema_catalog,
                    )
                except OdooSourceCaptureConfigurationError as error:
                    raise WorkspaceStateError(
                        "Prepared Odoo capture plans do not match the prepared schema"
                    ) from error
        self.repository.update_schema_scope(
            saved,
            expected_revision=workspace.revision,
            actor=actor,
            relationship_scope=relationship_scope,
            schema_catalog=schema_catalog,
            capture_selections=prepared_selections,
            verify_relationship_scope=publishing_capture or expected_capture_refresh is not None,
            expected_capture_refresh=expected_capture_refresh,
            expected_relationship_scope_content_hash=(
                current_scope.content_hash if current_scope is not None else None
            ),
            expected_model_catalog_content_hash=(
                expected_model_catalog_content_hash
                if schema_catalog is not None
                else None
            ),
        )
        return saved

    def record_credential_event(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        role: str,
        action: str,
        binding_hash: str,
        persistent: bool,
    ) -> None:
        """Audit a successful vault mutation without recording its secret."""

        canonical_workspace_id = _canonical_workspace_id(workspace_id)
        normalized_role = role.strip().upper()
        normalized_action = action.strip().upper()
        if normalized_role not in {"READ", "WRITE", "DESTINATION_READ"}:
            raise WorkspaceStateError("Credential audit role is invalid")
        if normalized_action not in {"STORED", "REPLACED"}:
            raise WorkspaceStateError("Credential audit action is invalid")
        if re.fullmatch(r"sha256:[0-9a-f]{64}", binding_hash) is None:
            raise WorkspaceStateError("Credential audit binding is invalid")
        self.authorization.require(
            actor,
            (
                Capability.SCHEMA_DISCOVER
                if normalized_role in {"READ", "DESTINATION_READ"}
                else Capability.EXPORT_PLAN_EXECUTE
            ),
            workspace_id=canonical_workspace_id,
        )
        self.repository.record_credential_event(
            canonical_workspace_id,
            event_type=(
                f"ODOO_{normalized_role}_CREDENTIAL_{normalized_action}"
            ),
            detail=(
                f"binding {binding_hash}; storage "
                f"{'OPERATING_SYSTEM_VAULT' if persistent else 'SESSION'}"
            ),
            actor=actor,
        )

    def record_recovery_credential_event(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        original_binding_hash: str,
        recovery_binding_hash: str,
        persistent: bool,
    ) -> None:
        """Audit recovery reauthorization without recording either secret."""

        canonical_workspace_id = _canonical_workspace_id(workspace_id)
        for value in (original_binding_hash, recovery_binding_hash):
            if re.fullmatch(r"sha256:[0-9a-f]{64}", value) is None:
                raise WorkspaceStateError(
                    "Recovery credential audit binding is invalid"
                )
        self.authorization.require(
            actor,
            Capability.EXPORT_PLAN_EXECUTE,
            workspace_id=canonical_workspace_id,
        )
        self.repository.record_credential_event(
            canonical_workspace_id,
            event_type="ODOO_WRITE_CREDENTIAL_REAUTHORIZED",
            detail=(
                f"original binding {original_binding_hash}; recovery binding "
                f"{recovery_binding_hash}; storage "
                f"{'OPERATING_SYSTEM_VAULT' if persistent else 'SESSION'}"
            ),
            actor=actor,
        )


    def record_transfer_recovery_credential_event(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        execution_run_id: str,
        receipt_hash: str,
        original_binding_hash: str,
        recovery_binding_hash: str,
        persistent: bool,
    ) -> None:
        """Audit a read-only transfer key check without changing original approval."""
        canonical_workspace_id = _canonical_workspace_id(workspace_id)
        for value in (receipt_hash, original_binding_hash, recovery_binding_hash):
            if re.fullmatch(r"sha256:[0-9a-f]{64}", value) is None:
                raise WorkspaceStateError("Transfer recovery audit evidence is invalid")
        try:
            canonical_run_id = str(UUID(execution_run_id))
        except (ValueError, TypeError, AttributeError) as error:
            raise WorkspaceStateError("Transfer recovery audit run is invalid") from error
        if (
            canonical_run_id != execution_run_id
            or original_binding_hash == recovery_binding_hash
        ):
            raise WorkspaceStateError("Transfer recovery audit authority is invalid")
        self.authorization.require(
            actor,
            Capability.EXPORT_PLAN_EXECUTE,
            workspace_id=canonical_workspace_id,
        )
        self.repository.record_credential_event(
            canonical_workspace_id,
            event_type="ODOO_DESTINATION_TRANSFER_RECOVERY_KEY_CHECKED",
            detail=(
                f"run {execution_run_id}; check {receipt_hash}; original binding "
                f"{original_binding_hash}; recovery binding {recovery_binding_hash}; "
                f"storage {'OPERATING_SYSTEM_VAULT' if persistent else 'SESSION'}; "
                "resumed write not authorized"
            ),
            actor=actor,
        )

    def record_credential_removal_receipt(
        self,
        *,
        receipt_hash: str,
        workspace_id: str,
        role: str,
        reason: str,
        connection_target_hash: str,
        credential_binding_hash: str | None,
        storage_class: str,
        removed_at: datetime,
        actor: Actor,
    ) -> None:
        """Retain one actor-bound receipt after a vault entry is removed."""

        canonical_workspace_id = _canonical_workspace_id(workspace_id)
        normalized_role = role.strip().upper()
        normalized_reason = reason.strip().upper()
        normalized_storage = storage_class.strip().upper()
        if normalized_role not in {"READ", "WRITE", "DESTINATION_READ"}:
            raise WorkspaceStateError("Credential removal role is invalid")
        if normalized_reason not in {
            "TARGET_CHANGED",
            "RECIPE_DELETED",
            "USER_REQUESTED",
        }:
            raise WorkspaceStateError("Credential removal reason is invalid")
        if normalized_storage not in {
            "SESSION",
            "OPERATING_SYSTEM_VAULT",
            "UNKNOWN",
        }:
            raise WorkspaceStateError("Credential removal storage class is invalid")
        for value, label in (
            (receipt_hash, "receipt"),
            (connection_target_hash, "connection target"),
        ):
            if re.fullmatch(r"sha256:[0-9a-f]{64}", value) is None:
                raise WorkspaceStateError(f"Credential removal {label} hash is invalid")
        if (
            credential_binding_hash is not None
            and re.fullmatch(
                r"sha256:[0-9a-f]{64}", credential_binding_hash
            )
            is None
        ):
            raise WorkspaceStateError("Credential removal binding hash is invalid")
        if removed_at.tzinfo is None:
            raise WorkspaceStateError("Credential removal time must be timezone-aware")
        self.authorization.require(
            actor,
            (
                Capability.RECIPE_DELETE
                if normalized_reason == "RECIPE_DELETED"
                else Capability.PROJECT_EDIT
            ),
            workspace_id=canonical_workspace_id,
        )
        self.repository.record_credential_removal_receipt(
            receipt_hash=receipt_hash,
            workspace_id=canonical_workspace_id,
            role=normalized_role,
            reason=normalized_reason,
            connection_target_hash=connection_target_hash,
            credential_binding_hash=credential_binding_hash,
            storage_class=normalized_storage,
            removed_at=removed_at,
            actor=actor,
        )

    def add_source_file(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        source_file: SourceFile,
    ) -> WorkspaceState:
        """Attach one source file before the workspace's tables are frozen."""

        workspace = self._source_files_editable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        if workspace.source_mode is not SourceMode.FILE:
            raise WorkspaceStateError("Odoo-source projects do not accept source files")
        if any(item.sha256 == source_file.sha256 for item in workspace.source_files):
            raise WorkspaceStateError("This exact source file is already registered")
        updated = replace(workspace, source_files=workspace.source_files + (source_file,))
        saved = replace(
            updated,
            revision=workspace.revision + 1,
            updated_at=_now(),
        )
        self.repository.add_source_file(
            saved,
            source_file,
            expected_revision=workspace.revision,
            actor=actor,
        )
        return saved

    def remove_source_file(
        self,
        workspace_id: str,
        file_id: str,
        *,
        actor: Actor,
        expected_revision: int,
    ) -> SourceFile:
        """Remove one source file before any table selection has been frozen."""

        workspace = self._source_files_editable(
            workspace_id,
            expected_revision,
            actor=actor,
        )
        if workspace.source_mode is not SourceMode.FILE:
            raise WorkspaceStateError("Odoo-source projects do not contain source files")
        source_file = next(
            (item for item in workspace.source_files if item.file_id == file_id),
            None,
        )
        if source_file is None:
            raise WorkspaceStateError("The selected source file is no longer in this workspace")
        saved = replace(
            workspace,
            source_files=tuple(
                item for item in workspace.source_files if item.file_id != file_id
            ),
            revision=workspace.revision + 1,
            updated_at=_now(),
        )
        self.repository.remove_source_file(
            saved,
            source_file,
            expected_revision=workspace.revision,
            actor=actor,
        )
        return source_file

    def _source_files_editable(
        self,
        workspace_id: str,
        expected_revision: int,
        *,
        actor: Actor,
    ) -> WorkspaceState:
        """Allow file-list amendments in draft or before registered table freeze."""

        _canonical_workspace_id(workspace_id)
        self.authorization.require(
            actor,
            Capability.PROJECT_EDIT,
            workspace_id=workspace_id,
        )
        workspace = self.repository.get(workspace_id)
        self.repository.assert_workspace_mutable(workspace.workspace_id)
        if workspace.revision != expected_revision:
            raise WorkspaceStateConflictError(
                "The workspace changed in another request; reload before continuing"
            )
        if workspace.status is WorkspaceStatus.CLOSED:
            raise WorkspaceStateError("Closed workspaces cannot be edited")
        return workspace

    def register(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
    ) -> WorkspaceState:
        """Register a complete draft and close the editable setup boundary.

        All problems from :func:`workspace_registration_problems` are returned together
        through ``WorkspaceRegistrationError``. Registration is workspace evidence,
        not mapping, normalization, package, or execution approval.
        """

        workspace = self._editable(
            workspace_id,
            expected_revision,
            actor=actor,
            capability=Capability.PROJECT_REGISTER,
        )
        problems = workspace_registration_problems(workspace)
        if problems:
            raise WorkspaceRegistrationError(problems)
        registered = replace(
            workspace,
            status=WorkspaceStatus.REGISTERED,
            registered_at=_now(),
        )
        return self._save(
            registered,
            workspace,
            "WORKSPACE_REGISTERED",
            actor=actor,
        )

    def _editable(
        self,
        workspace_id: str,
        expected_revision: int,
        *,
        actor: Actor,
        capability: Capability,
    ) -> WorkspaceState:
        _canonical_workspace_id(workspace_id)
        self.authorization.require(
            actor,
            capability,
            workspace_id=workspace_id,
        )
        workspace = self.repository.get(workspace_id)
        self.repository.assert_workspace_mutable(workspace.workspace_id)
        if workspace.revision != expected_revision:
            raise WorkspaceStateConflictError(
                "The workspace changed in another request; reload before continuing"
            )
        if workspace.status is not WorkspaceStatus.DRAFT:
            raise WorkspaceStateError("Registered or closed workspaces cannot be edited")
        return workspace

    def _save(
        self,
        updated: WorkspaceState,
        previous: WorkspaceState,
        event_type: str,
        *,
        actor: Actor,
        detail: str = "",
    ) -> WorkspaceState:
        saved = replace(
            updated,
            revision=previous.revision + 1,
            updated_at=_now(),
        )
        self.repository.save(
            saved,
            expected_revision=previous.revision,
            event_type=event_type,
            event_detail=detail,
            actor=actor,
        )
        return saved


def configure_transfer_destination_state(
    workspace: WorkspaceState,
    *,
    odoo_connection_mode: str,
    odoo_base_url: str,
    odoo_database: str,
    can_restore_to_declared_database: Callable[[str, str], bool] = lambda _base_url, _database: False,
) -> WorkspaceState:
    """Configure a bounded destination without changing its canonical source."""
    if workspace.source_mode is not SourceMode.ODOO:
        raise WorkspaceStateError(
            "A separate transfer destination is available only for Odoo source data"
        )
    if workspace.status is not WorkspaceStatus.REGISTERED:
        raise WorkspaceStateError(
            "Finish and register the Odoo source before connecting a destination"
        )
    try:
        connection_mode = OdooConnectionMode(odoo_connection_mode)
    except ValueError as error:
        raise WorkspaceStateError("Choose Local Odoo or Remote Odoo") from error
    try:
        base_url = validate_odoo_base_url(odoo_base_url, connection_mode)
    except ValueError as error:
        raise WorkspaceStateError(str(error)) from error
    database = _required_text(odoo_database, "Destination Odoo database")
    destination_hash = target_identity_hash(
        connection_mode=connection_mode.value,
        base_url=base_url,
        database=database,
    )
    source_hash = target_identity_hash(
        connection_mode=(
            workspace.odoo_connection_mode.value
            if workspace.odoo_connection_mode is not None
            else ""
        ),
        base_url=workspace.odoo_base_url,
        database=workspace.odoo_database,
    )
    candidate = replace(
        workspace,
        destination_odoo_connection_mode=connection_mode,
        destination_odoo_base_url=base_url,
        destination_odoo_database=database,
    )
    same_database = transfer_destination_matches_source(candidate)
    reset_admitted = bool(
        workspace.saved_restore_generation_id is not None
        and (destination_hash == source_hash or same_database)
        and can_restore_to_declared_database(base_url, database)
    )
    if (destination_hash == source_hash or same_database) and not reset_admitted:
        raise WorkspaceStateError(
            "Choose a different Odoo database, or declare that this database was recreated after the saved source was captured and start a fresh restore"
        )
    changed = (
        workspace.destination_odoo_connection_mode is not connection_mode
        or workspace.destination_odoo_base_url != base_url
        or workspace.destination_odoo_database != database
    )
    updated = replace(
        workspace,
        destination_odoo_connection_mode=connection_mode,
        destination_odoo_base_url=base_url,
        destination_odoo_database=database,
        saved_restore_database_reset_admitted=reset_admitted,
        destination_company=None if changed else workspace.destination_company,
        destination_verified_target_hash=(
            "" if changed else workspace.destination_verified_target_hash
        ),
        destination_verified_credential_binding_hash=(
            ""
            if changed
            else workspace.destination_verified_credential_binding_hash
        ),
        destination_verified_read_principal_hash=(
            "" if changed else workspace.destination_verified_read_principal_hash
        ),
        destination_verified_odoo_version=(
            "" if changed else workspace.destination_verified_odoo_version
        ),
        destination_verified_at=(
            None if changed else workspace.destination_verified_at
        ),
        destination_match_plan=(
            None if changed else workspace.destination_match_plan
        ),
        transfer_order_plan=(
            None if changed else workspace.transfer_order_plan
        ),
        transfer_review_package=(
            None if changed else workspace.transfer_review_package
        ),
        transfer_review_approval=(
            None if changed else workspace.transfer_review_approval
        ),
        transfer_preflight_report=(
            None if changed else workspace.transfer_preflight_report
        ),
    )
    return updated


def verify_transfer_destination_state(
    workspace: WorkspaceState,
    *,
    target_hash: str,
    credential_binding_hash: str,
    read_principal_hash: str,
    odoo_version: str,
) -> WorkspaceState:
    """Bind read-only evidence to the existing checked destination."""
    expected_target_hash = transfer_destination_identity_hash(workspace)
    if not expected_target_hash or target_hash != expected_target_hash:
        raise WorkspaceStateError(
            "The checked Odoo destination no longer matches the saved destination"
        )
    if not assess_odoo_operation(odoo_version, OdooOperation.CONNECT).allowed:
        raise WorkspaceStateError(
            "The destination Odoo version is not supported for connection"
        )
    updated = replace(
        workspace,
        destination_verified_target_hash=target_hash,
        destination_verified_credential_binding_hash=_required_text(
            credential_binding_hash,
            "Destination credential binding",
        ),
        destination_verified_read_principal_hash=_required_text(
            read_principal_hash,
            "Destination read principal",
        ),
        destination_verified_odoo_version=odoo_version,
        destination_verified_at=_now(),
    )
    return updated


def transfer_destination_identity_hash(workspace: WorkspaceState) -> str:
    """Return the exact configured destination identity, or an empty value."""

    if not workspace.destination_configured:
        return ""
    connection_mode = workspace.destination_odoo_connection_mode
    if connection_mode is None:
        raise WorkspaceStateError(
            "A configured destination requires its Odoo connection mode"
        )
    return target_identity_hash(
        connection_mode=connection_mode.value,
        base_url=workspace.destination_odoo_base_url,
        database=workspace.destination_odoo_database,
    )


def transfer_destination_matches_source(workspace: WorkspaceState) -> bool:
    """Whether source and destination identify the same Odoo database."""

    return bool(
        workspace.destination_configured
        and workspace.odoo_base_url
        and workspace.odoo_database
        and workspace.destination_odoo_base_url.rstrip("/").casefold()
        == workspace.odoo_base_url.rstrip("/").casefold()
        and workspace.destination_odoo_database.casefold()
        == workspace.odoo_database.casefold()
    )


def transfer_destination_workspace(workspace: WorkspaceState) -> WorkspaceState:
    """Project the destination through existing bounded Odoo read ports."""

    if not workspace.destination_configured:
        raise WorkspaceStateError("Configure the Odoo destination first")
    return replace(
        workspace,
        odoo_connection_mode=workspace.destination_odoo_connection_mode,
        odoo_base_url=workspace.destination_odoo_base_url,
        odoo_database=workspace.destination_odoo_database,
        odoo_company=workspace.destination_company,
        intended_applications=(),
        intended_models=(),
    )


def workspace_setup_requirements(
    workspace: WorkspaceState,
) -> tuple[WorkspaceSetupRequirement, ...]:
    """Return every unmet setup requirement with one owning browser step."""

    requirements: list[WorkspaceSetupRequirement] = []
    if workspace.source_mode is SourceMode.FILE and not workspace.source_files:
        requirements.append(
            WorkspaceSetupRequirement(
                code="SOURCE_FILE_REQUIRED",
                step=WorkspaceSetupStep.FILES,
                problem="At least one source file is required",
                guidance="Add at least one source file.",
            )
        )
    if (
        workspace.source_mode is SourceMode.ODOO
        and workspace.odoo_connection_mode is None
    ):
        requirements.append(
            WorkspaceSetupRequirement(
                code="ODOO_CONNECTION_MODE_REQUIRED",
                step=WorkspaceSetupStep.TARGET,
                problem="Choose a Local Odoo or Remote Odoo connection",
                guidance="Choose where Odoo is running.",
            )
        )
    if workspace.source_mode is SourceMode.ODOO and not workspace.odoo_base_url:
        requirements.append(
            WorkspaceSetupRequirement(
                code="ODOO_BASE_URL_REQUIRED",
                step=WorkspaceSetupStep.TARGET,
                problem="Odoo base URL is required",
                guidance="Enter the Odoo web address.",
            )
        )
    if workspace.source_mode is SourceMode.ODOO and not workspace.odoo_database:
        requirements.append(
            WorkspaceSetupRequirement(
                code="ODOO_DATABASE_REQUIRED",
                step=WorkspaceSetupStep.TARGET,
                problem="Odoo database is required",
                guidance="Enter the Odoo database name.",
            )
        )
    return tuple(requirements)


def workspace_setup_requirements_for_step(
    workspace: WorkspaceState,
    step: WorkspaceSetupStep,
) -> tuple[WorkspaceSetupRequirement, ...]:
    """Return only the unmet requirements owned by ``step``."""

    return tuple(
        requirement
        for requirement in workspace_setup_requirements(workspace)
        if requirement.step is step
    )


def workspace_registration_problems(workspace: WorkspaceState) -> tuple[str, ...]:
    """Return every user-actionable reason a draft cannot be registered."""

    return tuple(
        requirement.problem
        for requirement in workspace_setup_requirements(workspace)
    )


def _now() -> datetime:
    return datetime.now(UTC)


def _required_text(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise WorkspaceStateError(f"{label} is required")
    if len(cleaned) > 200:
        raise WorkspaceStateError(f"{label} is too long")
    return cleaned


def _optional_text(value: str, label: str) -> str:
    cleaned = value.strip()
    if len(cleaned) > 200:
        raise WorkspaceStateError(f"{label} is too long")
    return cleaned


def _clean_choices(values: Sequence[str]) -> tuple[str, ...]:
    cleaned = {value.strip() for value in values if value.strip()}
    return tuple(sorted(cleaned, key=str.casefold))


def _canonical_workspace_id(workspace_id: str) -> str:
    try:
        return str(UUID(workspace_id))
    except (ValueError, AttributeError) as error:
        raise WorkspaceStateNotFoundError("Invalid workspace identifier") from error
