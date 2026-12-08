"""Compose destination mapping with the existing ordinary target reader."""

from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationMatchingAdmissionService,
)
from impodo.application.data_version.company_destination_mapping_service import (
    CompanyDestinationMappingService,
)
from impodo.application.data_version.company_projection_admission import (
    CompanyProjectionAdmissionService,
)
from impodo.domain.workspace.workbench import (
    WorkspaceState,
    transfer_destination_workspace,
)

from .page_reads import run_local_operation_sync
from .target_readers import company_choice_connector


def destination_company_reader(
    workspace: WorkspaceState, secret: str
) -> Json2ReadConnector:
    return company_choice_connector(transfer_destination_workspace(workspace), secret)


def build_company_destination_mapping_service(
    source: CompanyProjectionAdmissionService,
    destination: CompanyDestinationMatchingAdmissionService,
) -> CompanyDestinationMappingService:
    """Share accepted source and target authority with matching, drafts and children."""
    return CompanyDestinationMappingService(
        source,
        destination,
        destination_company_reader,
        local_operation=run_local_operation_sync,
    )
