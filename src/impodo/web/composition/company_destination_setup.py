"""Review the initial separate destination of an accepted company capture.

The setup path is deliberately available only to the exact unused capture
workspace. It uses the same destination field transition, database binding
ledger, vault role and company reader as ordinary transfer. It cannot admit
an ordinary workbench, child run, prior load, or replacement database proof.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TypedDict
from uuid import UUID, uuid5

from impodo.adapters.duckdb.migration_workspace_state_repository import (
    MigrationWorkspaceStateRepository,
)
from impodo.application.data_version.company_destination_mapping_service import (
    CompanyDestinationChoiceReader,
    CompanyDestinationDiscovery,
)
from impodo.application.data_version.company_projection_admission import (
    AcceptedArchiveCompanyProjectionAdmission,
    AcceptedCompanyProjectionAdmission,
    CompanyProjectionAdmissionService,
)
from impodo.application.odoo_database_binding_service import OdooDatabaseBindingService
from impodo.application.shared.secrets import SecretStore, SecretStoreError
from impodo.application.workspace.access import (
    WorkspaceAccessContext,
    WorkspaceAccessService,
    bind_workspace_access_context,
)
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
    OdooDatabaseGeneration,
    database_scope_hash,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.shared.tenancy import AuthorizationReceipt, RequestOrganizationScope
from impodo.domain.workspace.workbench import (
    WorkspaceState,
    WorkspaceStateService,
    configure_transfer_destination_state,
    transfer_destination_identity_hash,
)
from impodo.web.target_credentials import (
    PreparedTargetCredential,
    TargetCredential,
    TargetCredentialRole,
    TargetCredentialStatus,
    audit_stored_target_credential,
    commit_target_credential,
    get_target_credential,
    get_target_credential_status,
    prepare_target_credential,
)

from .company_destination_mapping import destination_company_reader
from .page_reads import run_local_operation_sync


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationSetupState:
    """Read-only initial setup owner and optimistic revision, not a workbench permit."""

    acceptance_request_hash: str
    workspace: WorkspaceState = field(repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationStatus:
    """Current group Stage 4 projection; no permit to open an ordinary workspace."""

    acceptance_request_hash: str
    data_version_revision: int
    source_scope: OdooSourceCompanyScope = field(repr=False)
    workspace: WorkspaceState = field(repr=False)
    destination_binding: OdooDatabaseBinding | None
    credential_status: TargetCredentialStatus

    @property
    def ready_to_check_companies(self) -> bool:
        return bool(
            self.destination_binding is not None
            and self.workspace.destination_verified
            and self.credential_status.available
            and self.credential_status.binding_hash
            == self.workspace.destination_verified_credential_binding_hash
        )


@dataclass(frozen=True, slots=True, repr=False)
class _PreparedSetup:
    workspace: WorkspaceState
    candidate: WorkspaceState
    generation: OdooDatabaseGeneration
    previous_binding: OdooDatabaseBinding | None
    credential: TargetCredential
    prepared_credential: PreparedTargetCredential | None


_SetupSource = AcceptedCompanyProjectionAdmission | AcceptedArchiveCompanyProjectionAdmission


class _CheckedDestinationFields(TypedDict):
    verified_binding: OdooDatabaseBinding
    expected_revision: int
    odoo_connection_mode: str
    odoo_base_url: str
    odoo_database: str
    target_hash: str
    credential_binding_hash: str
    read_principal_hash: str
    odoo_version: str
    actor: Actor


class CompanyDestinationSetupService:
    """Check and save one initial group destination, without contacting its source."""

    def __init__(
        self,
        source: CompanyProjectionAdmissionService,
        access: WorkspaceAccessService,
        bindings: OdooDatabaseBindingService,
        workspaces: MigrationWorkspaceStateRepository,
        secret_store: SecretStore,
        reader_factory: Callable[[WorkspaceState, str], CompanyDestinationChoiceReader] = destination_company_reader,
    ) -> None:
        self._source = source
        self._access = access
        self._bindings = bindings
        self._workspaces = workspaces
        self._secrets = secret_store
        self._reader = reader_factory
        self._audit = WorkspaceStateService(workspaces, access)

    def _owner(self, accepted: _SetupSource, actor: Actor) -> WorkspaceAccessContext:
        receipt = accepted.receipt
        owner = (
            accepted.owner if isinstance(accepted, AcceptedArchiveCompanyProjectionAdmission)
            else self._access.require(actor, Capability.PROJECT_EDIT, workspace_id=accepted.source_workspace_id)
        )
        with bind_workspace_access_context(owner):
            for capability in (Capability.PROJECT_EDIT, Capability.PROTECTED_EVIDENCE_READ, Capability.MAPPING_EDIT,
                               Capability.EXPORT_PLAN_APPROVE, Capability.SCHEMA_DISCOVER):
                self._access.require(actor, capability, workspace_id=owner.workspace_id)
        if owner.project_id != receipt.project_id or owner.data_version_id != receipt.data_version_id:
            raise MigrationConflictError("The company destination setup owner changed")
        return owner

    def _read(self, accepted: _SetupSource, *, for_setup: bool = True) -> WorkspaceState:
        if isinstance(accepted, AcceptedArchiveCompanyProjectionAdmission):
            return self._workspaces.get_archive_company_destination_state(accepted, for_setup=for_setup)
        read = self._workspaces.get_company_destination_setup_state if for_setup else self._workspaces.get_company_destination_status_state
        return read(accepted.source_workspace_id, accepted_receipt=accepted.receipt)

    def _assert_source_current(self, accepted: _SetupSource, actor: Actor) -> None:
        if isinstance(accepted, AcceptedArchiveCompanyProjectionAdmission):
            self._source.assert_archive_current(accepted, actor=actor)
        else:
            self._source.assert_current(accepted, actor=actor)

    def initial(self, source_workspace_id: str, *, actor: Actor) -> CompanyDestinationSetupState:
        """Read the exact eligible initial state without a credential or extra Odoo calls."""
        accepted = self._source.admit(source_workspace_id, actor=actor)
        return self._initial(accepted, actor)

    def initial_archive(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str,
    ) -> CompanyDestinationSetupState:
        """Read exact accepted coordinator preparation without creating an engine."""
        accepted = self._source.admit_archive(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
        )
        return self._initial(accepted, actor)

    def _initial(self, accepted: _SetupSource, actor: Actor) -> CompanyDestinationSetupState:
        def read() -> CompanyDestinationSetupState:
            owner = self._owner(accepted, actor)
            with bind_workspace_access_context(owner):
                state = self._read(accepted)
                self._assert_source_current(accepted, actor)
            return CompanyDestinationSetupState(accepted.receipt.request_hash, state)

        return run_local_operation_sync(read)

    def project_sources(self, project_id: str, *, actor: Actor) -> dict[str, str]:
        """Read navigation-only committed source owners after Project authorization."""
        self._access.authorization.require(actor, Capability.PROJECT_VIEW, project_id=project_id)
        return run_local_operation_sync(
            self._workspaces.foundation.accepted_company_source_workspaces, project_id,
        )

    def status(self, source_workspace_id: str, *, actor: Actor) -> CompanyDestinationStatus:
        """Read the frozen group and current separate destination without Odoo calls."""
        accepted = self._source.admit(source_workspace_id, actor=actor)
        return self._status(accepted, actor, organization_id=accepted.receipt.organization_id)

    def status_archive(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str, scope: RequestOrganizationScope,
        authorization_receipt: AuthorizationReceipt,
    ) -> CompanyDestinationStatus:
        """Open a checked archive destination under the receiving request Organization."""
        accepted = self._source.admit_archive(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
        )
        return self._status(
            accepted, actor, organization_id=str(scope.organization_id),
            request_scope=scope, authorization_receipt=authorization_receipt,
        )

    def _status(
        self, accepted: _SetupSource, actor: Actor, *, organization_id: str,
        request_scope: RequestOrganizationScope | None = None,
        authorization_receipt: AuthorizationReceipt | None = None,
    ) -> CompanyDestinationStatus:
        def read() -> CompanyDestinationStatus:
            owner = self._owner(accepted, actor)
            with bind_workspace_access_context(owner):
                state = self._read(accepted, for_setup=False)
                binding = None
                if state.destination_configured:
                    binding = self._bindings.require_current(
                        owner.workspace_id, OdooDatabaseBindingRole.DESTINATION,
                        base_url=state.destination_odoo_base_url,
                        database=state.destination_odoo_database,
                        actor=actor, capability=Capability.EXPORT_PLAN_APPROVE,
                    )
                    if (
                        binding.organization_id != organization_id
                        or binding.scope_hash == accepted.scope.choice.database_scope_hash
                    ):
                        raise MigrationConflictError("The accepted group destination changed")
                    if request_scope is not None and authorization_receipt is not None:
                        generation = self._bindings.current(
                            owner.workspace_id, base_url=state.destination_odoo_base_url,
                            database=state.destination_odoo_database, actor=actor,
                            capability=Capability.EXPORT_PLAN_APPROVE,
                            scope=request_scope, authorization_receipt=authorization_receipt,
                        )
                        if generation.generation_hash != binding.generation_hash:
                            raise MigrationConflictError("The accepted archive destination changed")
                    state = replace(
                        state, destination_database_binding=binding,
                        destination_database_generation_hash=binding.generation_hash,
                        saved_restore_database_reset_admitted=False,
                    )
                credential = get_target_credential_status(
                    self._secrets, state, TargetCredentialRole.DESTINATION_TRANSFER,
                )
                self._assert_source_current(accepted, actor)
            return CompanyDestinationStatus(
                accepted.receipt.request_hash, accepted.data_version.optimistic_revision,
                accepted.scope, state, binding, credential,
            )

        return run_local_operation_sync(read)

    def check_and_save(
        self,
        source_workspace_id: str,
        *,
        expected_acceptance_request_hash: str,
        expected_revision: int,
        connection_mode: str,
        base_url: str,
        database: str,
        api_key: str,
        persistent: bool,
        actor: Actor,
        scope: RequestOrganizationScope,
        authorization_receipt: AuthorizationReceipt,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyDestinationDiscovery:
        """Verify one separate initial destination and reuse its checked company discovery.

        A submitted key remains uncommitted until identity checks complete. The
        first binding and credential must still be current when the setup saves.
        No ordinary target binding or load approval is granted.
        """
        require_not_cancelled(cancellation)
        accepted = self._source.admit(source_workspace_id, actor=actor)
        if accepted.receipt.request_hash != expected_acceptance_request_hash:
            raise MigrationConflictError("The accepted company source changed")
        return self._check_and_save_admitted(
            accepted, expected_revision=expected_revision, connection_mode=connection_mode,
            base_url=base_url, database=database, api_key=api_key, persistent=persistent,
            actor=actor, scope=scope, authorization_receipt=authorization_receipt, cancellation=cancellation,
        )

    def check_and_save_archive(
        self, project_id: str, data_version_id: str, *,
        expected_acceptance_request_hash: str, expected_revision: int,
        connection_mode: str, base_url: str, database: str, api_key: str,
        persistent: bool, actor: Actor, scope: RequestOrganizationScope,
        authorization_receipt: AuthorizationReceipt, cancellation: CancellationProbe | None = None,
    ) -> CompanyDestinationDiscovery:
        """Check a separate destination of the receiver-owned archive, not its former source."""
        require_not_cancelled(cancellation)
        accepted = self._source.admit_archive(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
        )
        return self._check_and_save_admitted(
            accepted, expected_revision=expected_revision, connection_mode=connection_mode,
            base_url=base_url, database=database, api_key=api_key, persistent=persistent,
            actor=actor, scope=scope, authorization_receipt=authorization_receipt, cancellation=cancellation,
        )

    def _check_and_save_admitted(
        self, accepted: _SetupSource, *, expected_revision: int, connection_mode: str,
        base_url: str, database: str, api_key: str, persistent: bool,
        actor: Actor, scope: RequestOrganizationScope,
        authorization_receipt: AuthorizationReceipt, cancellation: CancellationProbe | None,
    ) -> CompanyDestinationDiscovery:
        organization_id = (
            str(scope.organization_id) if isinstance(accepted, AcceptedArchiveCompanyProjectionAdmission)
            else accepted.receipt.organization_id
        )
        def prepare() -> _PreparedSetup:
            owner = self._owner(accepted, actor)
            with bind_workspace_access_context(owner):
                current = self._read(accepted)
                if current.revision != expected_revision:
                    raise MigrationConflictError("The company destination setup changed; reload it")
                candidate = configure_transfer_destination_state(
                    current, odoo_connection_mode=connection_mode,
                    odoo_base_url=base_url, odoo_database=database,
                )
                endpoint, db = candidate.destination_odoo_base_url, candidate.destination_odoo_database
                generation = self._bindings.current(
                    owner.workspace_id, base_url=endpoint, database=db,
                    actor=actor, capability=Capability.EXPORT_PLAN_APPROVE,
                    scope=scope, authorization_receipt=authorization_receipt,
                )
                if (
                    generation.scope_hash == accepted.scope.choice.database_scope_hash
                    or generation.organization_id != organization_id
                ):
                    raise MigrationConflictError("Choose a separate company destination database")
                previous = self._bindings.get(
                    owner.workspace_id, OdooDatabaseBindingRole.DESTINATION,
                    base_url=endpoint, database=db, actor=actor,
                    capability=Capability.EXPORT_PLAN_APPROVE,
                )
                if previous is not None:
                    self._bindings.assert_current(previous, actor=actor, capability=Capability.EXPORT_PLAN_APPROVE)
                prepared = prepare_target_credential(
                    self._secrets, candidate, TargetCredentialRole.DESTINATION_TRANSFER, api_key, persistent=persistent,
                ) if api_key.strip() else None
                credential = prepared.credential if prepared is not None else get_target_credential(
                    self._secrets, candidate, TargetCredentialRole.DESTINATION_TRANSFER,
                )
                if credential is None:
                    raise SecretStoreError("Enter the destination transfer key")
            return _PreparedSetup(current, candidate, generation, previous, credential, prepared)

        prepared = run_local_operation_sync(prepare)
        require_not_cancelled(cancellation)
        checked = self._reader(prepared.candidate, prepared.credential.secret).get_company_transfer_access()
        if (
            checked.odoo_major != accepted.odoo_major
            or checked.identity.target_hash != transfer_destination_identity_hash(prepared.candidate)
            or checked.identity.target_hash == accepted.scope.choice.selected.identity.target_hash
            or checked.identity.readable_models != ("res.company",)
        ):
            raise MigrationConflictError("The checked company destination does not match the accepted source major and reviewed endpoint")
        require_not_cancelled(cancellation)

        def finish() -> CompanyDestinationDiscovery:
            owner = self._owner(accepted, actor)
            with bind_workspace_access_context(owner):
                self._assert_source_current(accepted, actor)
                if self._read(accepted) != prepared.workspace:
                    raise MigrationConflictError("The company destination setup changed during checking")
                endpoint = prepared.candidate.destination_odoo_base_url
                db = prepared.candidate.destination_odoo_database
                generation = self._bindings.current(
                    owner.workspace_id, base_url=endpoint, database=db,
                    actor=actor, capability=Capability.EXPORT_PLAN_APPROVE,
                    scope=scope, authorization_receipt=authorization_receipt,
                )
                if generation != prepared.generation:
                    raise MigrationConflictError("The destination database was declared recreated during checking")
                latest = self._bindings.get(
                    owner.workspace_id, OdooDatabaseBindingRole.DESTINATION,
                    base_url=endpoint, database=db, actor=actor,
                    capability=Capability.EXPORT_PLAN_APPROVE,
                )
                if latest != prepared.previous_binding:
                    raise MigrationConflictError("The reviewed destination database binding changed during checking")
                pending = prepared.prepared_credential
                if pending is not None:
                    if self._secrets.get(pending.credential_id) != pending.expected_current:
                        raise SecretStoreError("The destination transfer key changed during checking")
                elif get_target_credential(self._secrets, prepared.candidate, TargetCredentialRole.DESTINATION_TRANSFER) != prepared.credential:
                    raise SecretStoreError("The destination transfer key changed during checking")
                require_not_cancelled(cancellation)

                if isinstance(accepted, AcceptedArchiveCompanyProjectionAdmission):
                    self._workspaces.initialize_archive_company_destination_state(
                        accepted, expected=prepared.workspace, actor=actor,
                    )

                def admit_group_review(bound_owner: WorkspaceAccessContext, role: OdooDatabaseBindingRole, scope_hash: str) -> None:
                    # Both roles use the ordinary ledger. Only a newly checked
                    # destination of this admitted capture may pass this guard.
                    if (
                        bound_owner != owner
                        or role is not OdooDatabaseBindingRole.DESTINATION
                        or scope_hash != prepared.generation.scope_hash
                        or self._read(accepted) != prepared.workspace
                    ):
                        raise MigrationConflictError("The initial company destination review changed")

                binding_service = OdooDatabaseBindingService(
                    self._access, self._bindings.authorization, self._bindings.repository,
                    review_admission=admit_group_review,
                )
                binding = binding_service.bind(
                    owner.workspace_id, OdooDatabaseBindingRole.DESTINATION,
                    base_url=endpoint, database=db,
                    expected_generation_hash=prepared.generation.generation_hash,
                    operation_id=str(uuid5(UUID(owner.workspace_id), f"database-review:DESTINATION:{database_scope_hash(endpoint, db)}")),
                    actor=actor, capability=Capability.EXPORT_PLAN_APPROVE,
                    scope=scope, authorization_receipt=authorization_receipt,
                )
                if pending is not None:
                    credential = commit_target_credential(self._secrets, pending)
                    audit_stored_target_credential(self._audit, prepared.candidate, TargetCredentialRole.DESTINATION_TRANSFER, credential, actor=actor)
                else:
                    credential = prepared.credential
                common: _CheckedDestinationFields = {
                    "verified_binding": binding, "expected_revision": prepared.workspace.revision,
                    "odoo_connection_mode": connection_mode, "odoo_base_url": endpoint, "odoo_database": db,
                    "target_hash": checked.identity.target_hash, "credential_binding_hash": credential.binding_hash,
                    "read_principal_hash": checked.identity.principal_hash, "odoo_version": f"{checked.odoo_major}.0", "actor": actor,
                }
                if isinstance(accepted, AcceptedArchiveCompanyProjectionAdmission):
                    saved = self._workspaces.save_archive_company_destination_setup(
                        accepted, organization_id=organization_id, **common,
                    )
                else:
                    saved = self._workspaces.save_company_destination_setup(
                        owner.workspace_id, accepted_receipt=accepted.receipt, **common,
                    )
            return CompanyDestinationDiscovery(
                accepted.source_workspace_id, accepted.receipt.request_hash,
                accepted.data_version.optimistic_revision, accepted.scope, binding,
                saved.revision, credential.binding_hash, checked,
                (actor.identity.issuer, actor.identity.subject_id),
            )

        return run_local_operation_sync(finish)
