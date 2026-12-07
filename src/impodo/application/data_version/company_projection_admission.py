"""Admit read-only projection of immutable accepted company source evidence."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from impodo.application.data_version.company_acceptance_receipt import (
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.odoo_company_scope import (
    OdooSourceCompanyScopeStore,
)
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    SourcePackageState,
)
from impodo.application.odoo_database_binding_service import OdooDatabaseBindingService
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.workspace.access import (
    WorkspaceAccessService,
    bind_workspace_access_context,
)
from impodo.domain.data_version.models import DataVersion, DataVersionState
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationOperationIntent,
    MigrationOperationState,
)
from impodo.domain.shared.access import Actor, Capability


class CompanyProjectionRepository(Protocol):
    """Read the accepted package and its registry freeze receipt."""

    def get_data_version(self, data_version_id: str) -> DataVersion: ...

    def get_source_package(
        self, data_version_id: str
    ) -> DataVersionSourcePackage | None: ...

    def get_operation_intent(self, operation_id: str) -> MigrationOperationIntent: ...


@dataclass(frozen=True, slots=True)
class _AcceptedProjectionControl:
    """Exact registry, source package and historical authority for one read."""

    data_version: DataVersion
    package: DataVersionSourcePackage
    receipt: CompanySourceAcceptanceReceipt
    intent: MigrationOperationIntent
    binding: OdooDatabaseBinding


@dataclass(frozen=True, slots=True)
class AcceptedCompanyProjectionAdmission:
    """Internal read packet, not a license to publish or to access Odoo.

    The caller must authenticate the remaining artifacts and perform the
    final control check before exposing a projection.
    """

    _control: _AcceptedProjectionControl = field(repr=False)
    scope: OdooSourceCompanyScope = field(repr=False)

    @property
    def package(self) -> DataVersionSourcePackage:
        return self._control.package

    @property
    def receipt(self) -> CompanySourceAcceptanceReceipt:
        return self._control.receipt

    @property
    def odoo_major(self) -> int:
        """Use the accepted verified major, never a live source or a default."""
        return self.scope.choice.selected.odoo_major


class CompanyProjectionAdmissionService:
    """Read protected accepted evidence through the shared freeze and access contracts."""

    def __init__(
        self,
        repository: CompanyProjectionRepository,
        access: WorkspaceAccessService,
        bindings: OdooDatabaseBindingService,
        protected: OdooSourceCompanyScopeStore,
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self.repository = repository
        self.access = access
        self.bindings = bindings
        self.protected = protected
        self._run_local = local_operation or direct_local_operation

    def admit(
        self, source_workspace_id: str, *, actor: Actor
    ) -> AcceptedCompanyProjectionAdmission:
        """Authorize and authenticate the immutable group before artifact scanning."""
        control = self._run_local(
            lambda: self._read_control(source_workspace_id, actor)
        )
        reference = control.package.odoo_company_scope
        if reference is None:
            raise MigrationConflictError("Accepted source company evidence is missing")
        receipt = control.receipt
        # Release all local owners before opening protected evidence. Nothing
        # in this path requires credentials or the current Odoo generation.
        scope = self.protected.read(
            receipt.project_id, receipt.data_version_id, reference
        )
        if (
            scope.project_id != receipt.project_id
            or scope.data_version_id != receipt.data_version_id
            or scope.content_hash != receipt.scope_hash
            or scope.generation_hash != receipt.generation_hash
            or scope.choice.database_scope_hash != receipt.database_scope_hash
        ):
            raise MigrationConflictError(
                "Accepted source company evidence does not match its receipt"
            )
        return AcceptedCompanyProjectionAdmission(control, scope)

    def assert_current(
        self, admission: AcceptedCompanyProjectionAdmission, *, actor: Actor
    ) -> None:
        """Fence the completed read against changed local authority or acceptance."""
        control = self._run_local(
            lambda: self._read_control(admission.receipt.source_workspace_id, actor)
        )
        if control != admission._control:
            raise MigrationConflictError(
                "Accepted company source changed during projection"
            )

    def _read_control(
        self, source_workspace_id: str, actor: Actor
    ) -> _AcceptedProjectionControl:
        # Authorize the actual Project, not a caller-supplied Project or
        # DataVersion ID, before opening either child or protected stores.
        owner = self.access.require(
            actor, Capability.PROJECT_VIEW, workspace_id=source_workspace_id
        )
        with bind_workspace_access_context(owner):
            self.access.require(
                actor,
                Capability.PROTECTED_EVIDENCE_READ,
                workspace_id=owner.workspace_id,
            )
            data = self.repository.get_data_version(owner.data_version_id)
            if (
                data.project_id != owner.project_id
                or data.data_version_id != owner.data_version_id
                or data.state is not DataVersionState.FROZEN
            ):
                raise MigrationConflictError(
                    "Complete company source acceptance before projecting data"
                )
            package = self.repository.get_source_package(owner.data_version_id)
            if (
                package is None
                or package.data_version_id != data.data_version_id
                or package.project_id != data.project_id
                or package.state is not SourcePackageState.FROZEN
                or package.company_acceptance is None
            ):
                raise MigrationConflictError(
                    "Complete company source acceptance before projecting data"
                )
            receipt = package.company_acceptance
            package.require_company_acceptance(receipt)
            if (
                receipt.source_workspace_id != owner.workspace_id
                or data.source_package_hash != receipt.package_hash
                or data.optimistic_revision
                != receipt.expected_data_version_revision + 1
                or data.frozen_at != package.frozen_at
            ):
                raise MigrationConflictError(
                    "Accepted company source does not match this DataVersion or workspace"
                )
            intent = self.repository.get_operation_intent(receipt.operation_id)
            if (
                intent.state is not MigrationOperationState.COMMITTED
                or intent.stage != "SOURCE_PACKAGE_FROZEN"
                or intent.last_error != ""
                or receipt.require_intent(intent) != package.frozen_at
            ):
                raise MigrationConflictError(
                    "Complete company source acceptance before projecting data"
                )
            binding = self.bindings.require_recorded_scope(
                owner.workspace_id,
                OdooDatabaseBindingRole.SOURCE,
                scope_hash=receipt.database_scope_hash,
                expected_binding_hash=receipt.source_binding_hash,
                actor=actor,
                capability=Capability.PROTECTED_EVIDENCE_READ,
            )
            if (
                binding.organization_id != receipt.organization_id
                or binding.generation_hash != receipt.generation_hash
            ):
                raise MigrationConflictError(
                    "Accepted source company authority does not match its receipt"
                )
            return _AcceptedProjectionControl(data, package, receipt, intent, binding)
