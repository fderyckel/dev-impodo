"""Compose the internal company group matcher with the existing target vault.

The group matching service deliberately remains read-only and is not exposed
as an ordinary authoring or Recipe route. A future consolidated review can use
this composition without introducing another credential or transfer engine.
"""

from __future__ import annotations

from impodo.adapters.duckdb.company_transfer_group_repository import (
    DuckDbCompanyTransferGroupRepository,
)
from impodo.adapters.duckdb.migration_foundation_repository import (
    MigrationFoundationRepository,
)
from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.adapters.protected_company_group_draft import (
    ProtectedCompanyGroupDraftStore,
)
from impodo.adapters.protected_project_evidence_store import (
    ProtectedProjectEvidenceStore,
)
from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationCredential,
    CompanyDestinationMatchingAdmissionService,
    CompanyDestinationWorkspaceReader,
)
from impodo.application.data_version.company_group_draft_service import (
    CompanyGroupDraftService,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyGroupIdentityService,
)
from impodo.application.data_version.company_group_matching_service import (
    CompanyDestinationGatewayFactory,
    CompanyGroupMatchingService,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjectionService,
)
from impodo.application.odoo_database_binding_service import OdooDatabaseBindingService
from impodo.application.shared.secrets import SecretStore
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.domain.odoo_source_capture import CancellationProbe
from impodo.domain.workspace.workbench import WorkspaceState
from impodo.web.composition.page_reads import run_local_operation_sync
from impodo.web.target_credentials import (
    TargetCredentialRole,
    get_target_credential,
)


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

    return CompanyGroupDraftService(
        access,
        _destination_admission(access, bindings, destination_workspaces, secret_store),
        DuckDbCompanyTransferGroupRepository(foundation),
        ProtectedCompanyGroupDraftStore(project_evidence),
        local_operation=run_local_operation_sync,
    )
