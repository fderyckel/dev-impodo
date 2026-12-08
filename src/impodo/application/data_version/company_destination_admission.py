"""Admit one exact live destination for an accepted group matching operation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Protocol

from impodo.application.data_version.company_acceptance_receipt import (
    CompanyCaptureAcceptanceReceipt,
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_projection_admission import (
    AcceptedArchiveCompanyProjectionAdmission,
    AcceptedGroupProjectionAdmission,
)
from impodo.application.data_version.company_source_projection import (
    AcceptedArchiveCompanyProjection,
)
from impodo.application.odoo_database_binding_service import OdooDatabaseBindingService
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.workspace.access import (
    WorkspaceAccessContext,
    WorkspaceAccessService,
    bind_workspace_access_context,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_transfer import OdooVerifiedCompanyChoice
from impodo.domain.odoo.compatibility import same_odoo_major
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.project.foundation import MigrationConflictError, require_hash
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import (
    SourceMode,
    WorkspaceState,
    WorkspaceStatus,
)


class CompanyDestinationWorkspaceReader(Protocol):
    """Read only an existing workbench on the exact accepted group DataVersion."""

    def get_archive_company_destination_state(
        self, accepted: AcceptedArchiveCompanyProjectionAdmission, *, for_setup: bool,
    ) -> WorkspaceState: ...

    def get_company_destination_state(
        self,
        workspace_id: str,
        *,
        accepted_receipt: CompanySourceAcceptanceReceipt,
        verified_binding: OdooDatabaseBinding,
    ) -> WorkspaceState: ...


@dataclass(frozen=True, slots=True)
class CompanyDestinationCredential:
    """A role-qualified destination transfer secret and its durable binding."""

    secret: str = field(repr=False)
    binding_hash: str

    def __post_init__(self) -> None:
        require_hash(self.binding_hash, "destination_credential_binding_hash")
        if not self.secret.strip():
            raise WorkspaceError("Enter the destination transfer key again")


@dataclass(frozen=True, slots=True)
class _DestinationClaims:
    receipt: CompanyCaptureAcceptanceReceipt
    source_receipt_hash: str
    mapping: CompanyProjectionMapping = field(repr=False)
    archive: AcceptedArchiveCompanyProjectionAdmission | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationDiscoveryAdmission:
    """Local authority for a read-only group choice, not durable permission."""

    receipt: CompanyCaptureAcceptanceReceipt
    odoo_major: int
    _actor: tuple[str, str] = field(repr=False)
    _source_owner: WorkspaceAccessContext
    _destination_owner: WorkspaceAccessContext
    workspace: WorkspaceState = field(repr=False)
    binding: OdooDatabaseBinding
    credential: CompanyDestinationCredential = field(repr=False)
    _archive: AcceptedArchiveCompanyProjectionAdmission | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationMatchingAdmission:
    """A reviewed mapping plus the same checked local destination authority."""

    _claims: _DestinationClaims = field(repr=False)
    _authority: CompanyDestinationDiscoveryAdmission = field(repr=False)

    @property
    def workspace(self) -> WorkspaceState:
        """The checked destination workspace, without changing its operation context."""
        return self._authority.workspace

    @property
    def binding(self) -> OdooDatabaseBinding:
        """The exact current destination generation binding."""
        return self._authority.binding

    @property
    def credential(self) -> CompanyDestinationCredential:
        """The existing destination-transfer credential for the admitted read."""
        return self._authority.credential

    @property
    def mapping_hash(self) -> str:
        """The exact reviewed mapping used for this group."""
        return self._claims.mapping.content_hash

    @property
    def source_receipt_hash(self) -> str:
        """The exact successful source projection used for this group."""
        return self._claims.source_receipt_hash


class CompanyDestinationMatchingAdmissionService:
    """Authorize and fence all singleton reads in two bounded local operations."""

    def __init__(
        self,
        access: WorkspaceAccessService,
        bindings: OdooDatabaseBindingService,
        workspace_query: CompanyDestinationWorkspaceReader,
        credential_reader: Callable[
            [WorkspaceState], CompanyDestinationCredential | None
        ],
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self.access = access
        self.bindings = bindings
        self.workspace_query = workspace_query
        self.credential_reader = credential_reader
        self._run_local = local_operation or direct_local_operation

    def admit(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
    ) -> CompanyDestinationMatchingAdmission:
        """Bind protected source views to actual, currently verified destination authority."""
        receipt = inputs.projection.receipt.acceptance
        binding = mapping.destination_binding
        archive = inputs.projection.admission if isinstance(inputs.projection, AcceptedArchiveCompanyProjection) else None
        if isinstance(receipt, CompanySourceAcceptanceReceipt):
            if archive is not None or (
                mapping.source_scope.archive_origin is not None
                or mapping.source_scope.generation_hash != receipt.generation_hash
                or mapping.source_scope.choice.database_scope_hash != receipt.database_scope_hash
                or binding.organization_id != receipt.organization_id
            ):
                raise MigrationConflictError("The reviewed live company source authority changed")
        elif (
            archive is None
            or archive.receipt != receipt
            or mapping.source_scope != archive.scope
            or binding.workspace_id != archive.coordinator.workspace_id
        ):
            raise MigrationConflictError("The reviewed archive source coordinator changed")
        if (
            mapping.source_package_hash != receipt.package_hash
            or mapping.acceptance_request_hash != receipt.request_hash
            or mapping.source_scope_hash != receipt.scope_hash
            or mapping.source_scope.project_id != receipt.project_id
            or mapping.source_scope.data_version_id != receipt.data_version_id
            or binding.project_id != receipt.project_id
            or binding.role is not OdooDatabaseBindingRole.DESTINATION
            or tuple(context.context_hash for context in inputs.contexts)
            != tuple(context.source.context_hash for context in mapping.contexts)
            or any(
                context.source_values.matching_workspace_id != binding.workspace_id
                or context.selection.data_version_id != receipt.data_version_id
                or not same_odoo_major(
                    context.schema.odoo_version,
                    f"{mapping.destination_choice.selected.odoo_major}.0",
                )
                for context in inputs.contexts
            )
        ):
            raise MigrationConflictError(
                "The reviewed company destination does not match the accepted source"
            )
        for model in inputs.projection.models:
            mapping.require_model(model)
        claims = _DestinationClaims(
            receipt, inputs.projection.receipt.content_hash, mapping, archive
        )
        return self._run_local(lambda: self._read_control(claims, actor))

    def assert_current(
        self,
        admission: CompanyDestinationMatchingAdmission,
        *,
        actor: Actor,
    ) -> None:
        """Reject any changed local authority, workbench evidence or credential."""
        if self._actor_key(actor) != admission._authority._actor:
            raise MigrationConflictError("Company destination matching actor changed")
        current = self._run_local(lambda: self._read_control(admission._claims, actor))
        if current != admission:
            raise MigrationConflictError(
                "The verified company destination changed during matching"
            )

    @staticmethod
    def _actor_key(actor: Actor) -> tuple[str, str]:
        return actor.identity.issuer, actor.identity.subject_id

    def admit_discovery(
        self,
        accepted: AcceptedGroupProjectionAdmission,
        binding: OdooDatabaseBinding,
        *,
        actor: Actor,
    ) -> CompanyDestinationDiscoveryAdmission:
        """Authorize an existing verified destination against authenticated source scope."""
        if isinstance(accepted, AcceptedArchiveCompanyProjectionAdmission):
            return self._run_local(lambda: self._read_archive_authority(accepted, binding, actor))
        return self._run_local(
            lambda: self._read_authority(
                accepted.receipt,
                binding,
                accepted.odoo_major,
                actor,
            )
        )

    def assert_discovery_current(
        self,
        admission: CompanyDestinationDiscoveryAdmission,
        *,
        actor: Actor,
    ) -> None:
        """Fence the live choice against the same actor, endpoint and credential."""
        if self._actor_key(actor) != admission._actor:
            raise MigrationConflictError("Company destination discovery actor changed")
        archive = admission._archive
        receipt = admission.receipt
        if archive is not None:
            current = self._run_local(
                lambda: self._read_archive_authority(archive, admission.binding, actor)
            )
        elif isinstance(receipt, CompanySourceAcceptanceReceipt):
            current = self._run_local(lambda: self._read_authority(
                receipt, admission.binding, admission.odoo_major, actor,
            ))
        else:
            raise MigrationConflictError("The archived destination authority is missing")
        if current != admission:
            raise MigrationConflictError(
                "The verified company destination changed during discovery"
            )

    def _read_archive_authority(
        self, accepted: AcceptedArchiveCompanyProjectionAdmission, binding: OdooDatabaseBinding,
        actor: Actor, *, choice: OdooVerifiedCompanyChoice | None = None,
    ) -> CompanyDestinationDiscoveryAdmission:
        """Authorize only the exact archive coordinator's fresh destination; no source binding."""
        owner = accepted.owner
        if (
            binding.project_id != owner.project_id
            or binding.workspace_id != owner.workspace_id
            or binding.role is not OdooDatabaseBindingRole.DESTINATION
            or binding.scope_hash == accepted.scope.choice.database_scope_hash
        ):
            raise MigrationConflictError("The archive destination belongs to another coordinator")
        with bind_workspace_access_context(owner):
            for capability in (Capability.PROJECT_VIEW, Capability.PROTECTED_EVIDENCE_READ, Capability.MAPPING_EDIT):
                self.access.require(actor, capability, workspace_id=owner.workspace_id)
            current = self.bindings.assert_current(binding, actor=actor, capability=Capability.MAPPING_EDIT)
            workspace = self.workspace_query.get_archive_company_destination_state(accepted, for_setup=False)
            workspace = replace(
                workspace, destination_database_binding=current,
                destination_database_generation_hash=current.generation_hash,
            )
            return self._admit_checked_workspace(
                accepted.receipt, binding, accepted.odoo_major, actor,
                owner, owner, workspace, current, choice, archive=accepted,
            )

    def _read_control(
        self,
        claims: _DestinationClaims,
        actor: Actor,
    ) -> CompanyDestinationMatchingAdmission:
        mapping = claims.mapping
        if claims.archive is not None:
            authority = self._read_archive_authority(
                claims.archive, mapping.destination_binding, actor, choice=mapping.destination_choice,
            )
        elif isinstance(claims.receipt, CompanySourceAcceptanceReceipt):
            authority = self._read_authority(
                claims.receipt, mapping.destination_binding,
                mapping.source_scope.choice.selected.odoo_major,
                actor, choice=mapping.destination_choice,
            )
        else:
            raise MigrationConflictError("Company archive matching authority is missing")
        return CompanyDestinationMatchingAdmission(claims, authority)

    def _read_authority(
        self,
        receipt: CompanySourceAcceptanceReceipt,
        binding: OdooDatabaseBinding,
        odoo_major: int,
        actor: Actor,
        *,
        choice: OdooVerifiedCompanyChoice | None = None,
    ) -> CompanyDestinationDiscoveryAdmission:
        if (
            binding.project_id != receipt.project_id
            or binding.organization_id != receipt.organization_id
            or binding.role is not OdooDatabaseBindingRole.DESTINATION
            or binding.scope_hash == receipt.database_scope_hash
            or odoo_major not in (19, 20)
        ):
            raise MigrationConflictError(
                "The reviewed company destination does not match the accepted source"
            )
        source = self.access.require(
            actor,
            Capability.PROJECT_VIEW,
            workspace_id=receipt.source_workspace_id,
        )
        with bind_workspace_access_context(source):
            self.access.require(
                actor,
                Capability.PROTECTED_EVIDENCE_READ,
                workspace_id=source.workspace_id,
            )
            if (
                source.project_id != receipt.project_id
                or source.data_version_id != receipt.data_version_id
            ):
                raise MigrationConflictError(
                    "The accepted source belongs to another DataVersion"
                )
            if binding.workspace_id == source.workspace_id:
                return self._read_destination(
                    receipt, binding, odoo_major, actor, source, choice
                )
        return self._read_destination(
            receipt, binding, odoo_major, actor, source, choice
        )

    def _read_destination(
        self,
        receipt: CompanySourceAcceptanceReceipt,
        binding: OdooDatabaseBinding,
        odoo_major: int,
        actor: Actor,
        source: WorkspaceAccessContext,
        choice: OdooVerifiedCompanyChoice | None,
    ) -> CompanyDestinationDiscoveryAdmission:
        destination = self.access.require(
            actor,
            Capability.MAPPING_EDIT,
            workspace_id=binding.workspace_id,
        )
        with bind_workspace_access_context(destination):
            self.access.require(
                actor,
                Capability.PROTECTED_EVIDENCE_READ,
                workspace_id=destination.workspace_id,
            )
            if (
                destination.project_id != source.project_id
                or destination.data_version_id != source.data_version_id
            ):
                raise MigrationConflictError(
                    "The company destination belongs to another DataVersion"
                )
            current = self.bindings.assert_current(
                binding,
                actor=actor,
                capability=Capability.MAPPING_EDIT,
            )
            workspace = self.workspace_query.get_company_destination_state(
                destination.workspace_id,
                accepted_receipt=receipt,
                verified_binding=current,
            )
            return self._admit_checked_workspace(
                receipt, binding, odoo_major, actor, source, destination, workspace, current, choice,
            )

    def _admit_checked_workspace(
        self, receipt: CompanyCaptureAcceptanceReceipt, binding: OdooDatabaseBinding,
        odoo_major: int, actor: Actor, source: WorkspaceAccessContext,
        destination: WorkspaceAccessContext, workspace: WorkspaceState, current: OdooDatabaseBinding,
        choice: OdooVerifiedCompanyChoice | None,
        *, archive: AcceptedArchiveCompanyProjectionAdmission | None = None,
    ) -> CompanyDestinationDiscoveryAdmission:
        if (
            workspace.workspace_id != destination.workspace_id
            or workspace.status is WorkspaceStatus.CLOSED
            or workspace.source_mode is not SourceMode.ODOO
            or not workspace.destination_verified
            or workspace.destination_database_binding != current
            or workspace.destination_database_generation_hash
            != binding.generation_hash
            or not same_odoo_major(
                workspace.destination_verified_odoo_version,
                f"{odoo_major}.0",
            )
            or (
                choice is not None
                and (
                    current.scope_hash != choice.database_scope_hash
                    or workspace.destination_verified_target_hash
                    != choice.selected.identity.target_hash
                    or workspace.destination_verified_read_principal_hash
                    != choice.selected.identity.principal_hash
                    or choice.selected.odoo_major != odoo_major
                )
            )
        ):
            raise WorkspaceError(
                "Verify the reviewed company destination again before matching"
            )
        credential = self.credential_reader(workspace)
        if (
            credential is None
            or credential.binding_hash
            != workspace.destination_verified_credential_binding_hash
        ):
            raise WorkspaceError(
                "Enter the current destination transfer key and verify it again"
            )
        return CompanyDestinationDiscoveryAdmission(
            receipt,
            odoo_major,
            self._actor_key(actor),
            source,
            destination,
            workspace,
            current,
            credential, archive,
        )
