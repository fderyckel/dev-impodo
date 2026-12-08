"""Compose the internal company group matcher with the existing target vault.

The group matching service deliberately remains read-only and is not exposed
as an ordinary authoring or Recipe route. A future consolidated review can use
this composition without introducing another credential or transfer engine.
"""

from __future__ import annotations

from dataclasses import dataclass

from impodo.adapters.duckdb.company_group_approval_repository import (
    DuckDbCompanyGroupApprovalRepository,
)
from impodo.adapters.duckdb.company_group_child_repository import (
    DuckDbCompanyGroupChildRepository,
)
from impodo.adapters.duckdb.company_group_compiled_repository import (
    DuckDbCompanyGroupCompiledRepository,
)
from impodo.adapters.duckdb.company_group_execution_journal import (
    DuckDbCompanyGroupExecutionJournal,
)
from impodo.adapters.duckdb.company_group_execution_repository import (
    DuckDbCompanyGroupExecutionRepository,
)
from impodo.adapters.duckdb.company_mapping_selection_repository import (
    DuckDbCompanyMappingSelectionRepository,
)
from impodo.adapters.duckdb.company_transfer_group_repository import (
    DuckDbCompanyTransferGroupRepository,
)
from impodo.adapters.duckdb.migration_foundation_repository import (
    MigrationFoundationRepository,
)
from impodo.adapters.duckdb.migration_workspace_state_repository import (
    MigrationWorkspaceStateRepository,
)
from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.adapters.odoo.company_group_native_probe import (
    Json2CompanyNativeProbeGateway,
)
from impodo.adapters.protected_company_compiled_drafts import (
    ProtectedCompanyCompiledDraftStore,
)
from impodo.adapters.protected_company_group_draft import (
    ProtectedCompanyGroupDraftStore,
)
from impodo.adapters.protected_company_mapping_selection import (
    ProtectedCompanyMappingSelectionStore,
)
from impodo.adapters.protected_odoo_company_capture import (
    ProtectedOdooCompanyCaptureStore,
)
from impodo.adapters.protected_odoo_source_company_scope import (
    ProtectedOdooSourceCompanyScopeStore,
)
from impodo.adapters.protected_project_evidence_store import (
    ProtectedProjectEvidenceStore,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingSourceService,
)
from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationCredential,
    CompanyDestinationMatchingAdmissionService,
    CompanyDestinationWorkspaceReader,
)
from impodo.application.data_version.company_destination_mapping_service import (
    CompanyDestinationMappingService,
)
from impodo.application.data_version.company_group_approval_service import (
    CompanyGroupApprovalService,
)
from impodo.application.data_version.company_group_child_service import (
    CompanyGroupChildService,
)
from impodo.application.data_version.company_group_compiled_publication import (
    CompanyCompiledDraftPublication,
)
from impodo.application.data_version.company_group_draft_service import (
    CompanyGroupDraftService,
)
from impodo.application.data_version.company_group_execution_service import (
    CompanyGroupExecutionService,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyGroupIdentityService,
)
from impodo.application.data_version.company_group_matching_service import (
    CompanyDestinationGatewayFactory,
    CompanyGroupMatchingService,
)
from impodo.application.data_version.company_group_native_dispatch import (
    CompanyGroupNativeDispatcher,
)
from impodo.application.data_version.company_group_native_probe import (
    CompanyNativeExecutionGateway,
)
from impodo.application.data_version.company_group_preflight import (
    CompanyGroupPreflightService,
)
from impodo.application.data_version.company_mapping_selection_service import (
    CompanyMappingSelectionService,
)
from impodo.application.data_version.company_projection_admission import (
    CompanyProjectionAdmissionService,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjectionService,
)
from impodo.application.odoo_database_binding_service import OdooDatabaseBindingService
from impodo.application.shared.artifacts import DataVersionSourceArtifactStore
from impodo.application.shared.secrets import SecretStore
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.domain.odoo_source_capture import CancellationProbe
from impodo.domain.workspace.workbench import WorkspaceState
from impodo.web.composition.page_reads import run_local_operation_sync
from impodo.web.target_credentials import (
    TargetCredentialRole,
    get_target_credential,
)

from .company_destination_mapping import build_company_destination_mapping_service
from .company_destination_setup import CompanyDestinationSetupService


def _destination_gateway(
    workspace: WorkspaceState, secret: str, cancellation: CancellationProbe | None
) -> Json2CompanyDestinationMatchingGateway:
    return Json2CompanyDestinationMatchingGateway(
        workspace, secret, cancellation=cancellation
    )


def build_company_group_matching_service(
    *,
    access: WorkspaceAccessService,
    bindings: OdooDatabaseBindingService,
    destination_workspaces: CompanyDestinationWorkspaceReader,
    secret_store: SecretStore,
    projection: CompanySourceProjectionService,
    gateway_factory: CompanyDestinationGatewayFactory = _destination_gateway,
) -> CompanyGroupMatchingService:
    """Use the actual destination transfer envelope and bounded local operations."""

    return CompanyGroupMatchingService(
        _destination_admission(access, bindings, destination_workspaces, secret_store),
        gateway_factory,
        CompanyGroupIdentityService(projection),
    )


def _destination_admission(
    access: WorkspaceAccessService,
    bindings: OdooDatabaseBindingService,
    destination_workspaces: CompanyDestinationWorkspaceReader,
    secret_store: SecretStore,
) -> CompanyDestinationMatchingAdmissionService:
    def destination_credential(
        workspace: WorkspaceState,
    ) -> CompanyDestinationCredential | None:
        credential = get_target_credential(
            secret_store, workspace, TargetCredentialRole.DESTINATION_TRANSFER
        )
        if credential is None:
            return None
        return CompanyDestinationCredential(
            secret=credential.secret, binding_hash=credential.binding_hash
        )

    return CompanyDestinationMatchingAdmissionService(
        access,
        bindings,
        destination_workspaces,
        destination_credential,
        local_operation=run_local_operation_sync,
    )


def build_company_group_draft_service(
    *,
    access: WorkspaceAccessService,
    bindings: OdooDatabaseBindingService,
    destination_workspaces: CompanyDestinationWorkspaceReader,
    secret_store: SecretStore,
    foundation: MigrationFoundationRepository,
    project_evidence: ProtectedProjectEvidenceStore,
) -> CompanyGroupDraftService:
    """Save protected DRAFT history without ordinary workspace or child provisioning."""

    return _draft_service(
        access,
        _destination_admission(access, bindings, destination_workspaces, secret_store),
        foundation,
        project_evidence,
    )


def _draft_service(
    access: WorkspaceAccessService,
    admission: CompanyDestinationMatchingAdmissionService,
    foundation: MigrationFoundationRepository,
    project_evidence: ProtectedProjectEvidenceStore,
) -> CompanyGroupDraftService:
    return CompanyGroupDraftService(
        access,
        admission,
        DuckDbCompanyTransferGroupRepository(foundation),
        ProtectedCompanyGroupDraftStore(project_evidence),
        local_operation=run_local_operation_sync,
    )


def build_company_group_child_service(
    *,
    access: WorkspaceAccessService,
    bindings: OdooDatabaseBindingService,
    destination_workspaces: CompanyDestinationWorkspaceReader,
    secret_store: SecretStore,
    foundation: MigrationFoundationRepository,
    project_evidence: ProtectedProjectEvidenceStore,
) -> CompanyGroupChildService:
    """Provision only verified group-owned child DRAFT foundations."""
    admission = _destination_admission(
        access, bindings, destination_workspaces, secret_store
    )
    return _child_service(
        access,
        admission,
        _draft_service(access, admission, foundation, project_evidence),
        foundation,
        project_evidence,
    )[0]


def _child_service(
    access: WorkspaceAccessService,
    admission: CompanyDestinationMatchingAdmissionService,
    drafts: CompanyGroupDraftService,
    foundation: MigrationFoundationRepository,
    project_evidence: ProtectedProjectEvidenceStore,
) -> tuple[
    CompanyGroupChildService,
    CompanyCompiledDraftPublication,
    DuckDbCompanyGroupCompiledRepository,
]:
    repository = DuckDbCompanyGroupChildRepository(foundation)
    compiled_repository = DuckDbCompanyGroupCompiledRepository(repository)
    publication = CompanyCompiledDraftPublication(
        access,
        admission,
        compiled_repository,
        ProtectedCompanyCompiledDraftStore(project_evidence),
        local_operation=run_local_operation_sync,
    )
    return CompanyGroupChildService(
        access,
        admission,
        drafts,
        repository,
        publication,
        local_operation=run_local_operation_sync,
    ), publication, compiled_repository


@dataclass(frozen=True, slots=True)
class CompanyTransferGroupRuntime:
    """The coherent group source, matching and protected DRAFT services."""

    source: CompanyContextMatchingSourceService
    destination_setup: CompanyDestinationSetupService
    mapping: CompanyDestinationMappingService
    mapping_selection: CompanyMappingSelectionService
    matching: CompanyGroupMatchingService
    drafts: CompanyGroupDraftService
    children: CompanyGroupChildService
    preflight: CompanyGroupPreflightService
    approvals: CompanyGroupApprovalService
    execution: CompanyGroupNativeDispatcher
    projection: CompanySourceProjectionService


def build_company_transfer_group_runtime(
    *,
    access: WorkspaceAccessService,
    bindings: OdooDatabaseBindingService,
    destination_workspaces: MigrationWorkspaceStateRepository,
    secret_store: SecretStore,
    foundation: MigrationFoundationRepository,
    artifacts: DataVersionSourceArtifactStore,
    project_evidence: ProtectedProjectEvidenceStore,
    gateway_factory: CompanyDestinationGatewayFactory = _destination_gateway,
    native_gateway: CompanyNativeExecutionGateway | None = None,
) -> CompanyTransferGroupRuntime:
    """Connect accepted source evidence and one exact destination authority."""
    projection_admission = CompanyProjectionAdmissionService(
        foundation,
        access,
        bindings,
        ProtectedOdooSourceCompanyScopeStore(project_evidence),
        local_operation=run_local_operation_sync,
    )
    projection = CompanySourceProjectionService(
        projection_admission,
        CompanyCaptureEvidenceVerifier(
            artifacts, ProtectedOdooCompanyCaptureStore(project_evidence)
        ),
    )
    admission = _destination_admission(
        access, bindings, destination_workspaces, secret_store
    )
    drafts = _draft_service(access, admission, foundation, project_evidence)
    children, publication, compiled_repository = _child_service(
        access, admission, drafts, foundation, project_evidence
    )
    matching = CompanyGroupMatchingService(
        admission, gateway_factory, CompanyGroupIdentityService(projection)
    )
    preflight = CompanyGroupPreflightService(drafts, publication, matching)
    mapping = build_company_destination_mapping_service(projection_admission, admission)
    mapping_selection = CompanyMappingSelectionService(
        access, bindings, projection_admission, admission, mapping,
        DuckDbCompanyMappingSelectionRepository(DuckDbCompanyTransferGroupRepository(foundation)),
        ProtectedCompanyMappingSelectionStore(project_evidence),
        local_operation=run_local_operation_sync,
    )
    approval_repository = DuckDbCompanyGroupApprovalRepository(compiled_repository)
    approvals = CompanyGroupApprovalService(access, admission, drafts, publication, preflight,
        approval_repository, local_operation=run_local_operation_sync)
    execution_repository = DuckDbCompanyGroupExecutionRepository(approval_repository)
    native = native_gateway or Json2CompanyNativeProbeGateway()
    execution = CompanyGroupNativeDispatcher(
        CompanyGroupExecutionService(access, admission, drafts, publication, preflight, approvals,
            execution_repository, native, local_operation=run_local_operation_sync),
        execution_repository, DuckDbCompanyGroupExecutionJournal(execution_repository, destination_workspaces),
        admission, native, local_operation=run_local_operation_sync,
    )
    return CompanyTransferGroupRuntime(
        CompanyContextMatchingSourceService(projection),
        CompanyDestinationSetupService(
            projection_admission,
            access,
            bindings,
            destination_workspaces,
            secret_store,
        ),
        mapping,
        mapping_selection,
        matching,
        drafts,
        children,
        preflight,
        approvals,
        execution,
        projection,
    )
