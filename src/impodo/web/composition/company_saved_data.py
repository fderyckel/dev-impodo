"""Compose retained multi-company archives with the shared source projection."""

from impodo.adapters.duckdb.migration_foundation_repository import (
    MigrationFoundationRepository,
)
from impodo.adapters.duckdb.odoo_saved_company_archive import (
    OdooSavedCompanyArchiveBackend,
)
from impodo.adapters.duckdb.odoo_saved_company_archive_import import (
    OdooSavedCompanyArchiveImporter,
)
from impodo.adapters.duckdb.odoo_saved_data_repository import (
    DuckDbSavedOdooDataRepository,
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
from impodo.application.data_version.company_archive_source import (
    CompanyArchiveSourceAcceptanceService,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCaptureArtifactPublisher,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjectionService,
)
from impodo.application.odoo_saved_archive_use import ReadHolderAuthority
from impodo.application.odoo_saved_company_archive import OdooSavedCompanyArchiveService
from impodo.application.odoo_saved_company_data_service import (
    OdooSavedCompanyDataService,
)
from impodo.application.shared.artifacts import DataVersionSourceArtifactStore
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.web.composition.page_reads import run_local_operation_sync


def build_company_saved_archive_runtime(
    *,
    foundation: MigrationFoundationRepository,
    repository: DuckDbSavedOdooDataRepository,
    access: WorkspaceAccessService,
    projection: CompanySourceProjectionService,
    artifacts: DataVersionSourceArtifactStore,
    project_evidence: ProtectedProjectEvidenceStore,
    read_holder_authority: ReadHolderAuthority | None = None,
) -> OdooSavedCompanyArchiveService:
    """Use the same accepted source projection and immutable project evidence."""
    saved = OdooSavedCompanyDataService(
        repository, access, projection, local_operation=run_local_operation_sync,
        read_holder_authority=read_holder_authority,
    )
    observations = ProtectedOdooCompanyCaptureStore(project_evidence)
    importer = OdooSavedCompanyArchiveImporter(foundation, project_evidence)
    acceptor = CompanyArchiveSourceAcceptanceService(
        foundation,
        access.authorization,
        importer,
        ProtectedOdooSourceCompanyScopeStore(project_evidence),
        artifacts,
        CompanyCaptureArtifactPublisher(artifacts, observations),
        CompanyCaptureEvidenceVerifier(artifacts, observations),
        local_operation=run_local_operation_sync,
    )
    return OdooSavedCompanyArchiveService(
        saved,
        OdooSavedCompanyArchiveBackend(artifacts, observations),
        importer=importer,
        source_acceptor=acceptor,
        read_holder_authority=read_holder_authority,
    )
