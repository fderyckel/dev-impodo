"""Start a fresh Authoring lineage when frozen Odoo source scope changes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid5

from impodo.application.data_version.company_acceptance_receipt import (
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.service import DataVersionService
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    DataVersionSourcePackageService,
    SourcePackageOrigin,
    SourcePackageState,
)
from impodo.application.project.service import MigrationProjectService
from impodo.application.run.service import MigrationRunService
from impodo.application.workspace.service import MigrationWorkspaceService
from impodo.domain.data_version.models import (
    DataVersion,
    DataVersionPurpose,
    DataVersionState,
)
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    MigrationNotFoundError,
    MigrationOperationKind,
    MigrationOperationState,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.project.models import MigrationProject
from impodo.domain.run.models import MigrationRun, MigrationRunPurpose
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.models import MigrationWorkspace
from impodo.domain.workspace.workbench import (
    SourceMode,
    WorkspaceState,
    WorkspaceStateNotFoundError,
    WorkspaceStateService,
)


@dataclass(frozen=True, slots=True)
class OdooSourceSuccessor:
    """Return the fresh roots created for one frozen-source restart."""

    project: MigrationProject
    data_version: DataVersion
    run: MigrationRun
    workspace: MigrationWorkspace
    workspace_state: WorkspaceState


class CompanySourceRestartStateReader(Protocol):
    """Read the exact accepted source without admitting an ordinary workbench."""

    def __call__(
        self, workspace_id: str, *, accepted_receipt: CompanySourceAcceptanceReceipt,
    ) -> WorkspaceState: ...


class OdooSourceRestartService:
    """Create an idempotent successor without rewriting frozen source evidence."""

    def __init__(
        self,
        *,
        projects: MigrationProjectService,
        data_versions: DataVersionService,
        runs: MigrationRunService,
        workspaces: MigrationWorkspaceService,
        source_packages: DataVersionSourcePackageService,
        workspace_states: WorkspaceStateService,
        company_source_state_reader: CompanySourceRestartStateReader | None = None,
    ) -> None:
        self.projects = projects
        self.data_versions = data_versions
        self.runs = runs
        self.workspaces = workspaces
        self.source_packages = source_packages
        self.workspace_states = workspace_states
        self.company_source_state_reader = company_source_state_reader

    def start(
        self,
        predecessor_workspace_id: str,
        *,
        actor: Actor,
        request_id: str,
        odoo_connection_mode: str,
        odoo_base_url: str,
        odoo_database: str,
        intended_applications: tuple[str, ...],
        intended_models: tuple[str, ...] | None = None,
    ) -> OdooSourceSuccessor:
        """Create or resume one clean Odoo-source Authoring successor."""

        predecessor_workspace_id = require_uuid(
            predecessor_workspace_id,
            "predecessor_workspace_id",
        )
        request_id = require_uuid(request_id, "request_id")
        predecessor = self.workspaces.get(
            predecessor_workspace_id,
            actor=actor,
        )
        predecessor_data = self.data_versions.get(
            predecessor.data_version_id,
            actor=actor,
        )
        predecessor_run = self.runs.get(
            predecessor.migration_run_id,
            actor=actor,
        )
        predecessor_state = self.workspace_states.repository.get(
            predecessor_workspace_id
        )
        return self._start_from_predecessor(
            predecessor, predecessor_data, predecessor_run, predecessor_state,
            actor=actor, request_id=request_id, odoo_connection_mode=odoo_connection_mode,
            odoo_base_url=odoo_base_url, odoo_database=odoo_database,
            intended_applications=intended_applications, intended_models=intended_models,
        )

    def start_company(
        self, predecessor_workspace_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str, expected_data_version_revision: int,
    ) -> OdooSourceSuccessor:
        """Create a fresh draft from the exact accepted group; copy no write authority."""
        predecessor_workspace_id = require_uuid(predecessor_workspace_id, "predecessor_workspace_id")
        require_hash(expected_acceptance_request_hash, "acceptance_request_hash")
        require_revision(expected_data_version_revision, "data_version_revision")
        reader = self.company_source_state_reader
        if reader is None:
            raise MigrationFoundationError("Multi-company source restart is unavailable")
        for capability in (Capability.SOURCE_CONFIGURE, Capability.PROTECTED_EVIDENCE_READ):
            self.workspace_states.authorization.require(actor, capability, workspace_id=predecessor_workspace_id)
        predecessor = self.workspaces.get(predecessor_workspace_id, actor=actor)
        data = self.data_versions.get(predecessor.data_version_id, actor=actor)
        run = self.runs.get(predecessor.migration_run_id, actor=actor)
        package = self.source_packages.repository.get_source_package(data.data_version_id)
        receipt = package.company_acceptance if package is not None else None
        if (
            package is None or receipt is None
            or package.project_id != predecessor.project_id
            or receipt.source_workspace_id != predecessor_workspace_id
            or receipt.request_hash != expected_acceptance_request_hash
            or data.optimistic_revision != expected_data_version_revision
            or data.optimistic_revision != receipt.expected_data_version_revision + 1
            or data.source_package_hash != receipt.package_hash
        ):
            raise MigrationFoundationError("Review the exact retained company capture before refreshing")
        package.require_company_acceptance(receipt)
        state = reader(predecessor_workspace_id, accepted_receipt=receipt)
        if state.odoo_connection_mode is None:
            raise MigrationFoundationError("The retained source connection is unavailable")
        # One retry-stable successor for this immutable accepted capture. A
        # later destination review cannot change the source refresh identity.
        request_id = str(uuid5(UUID(predecessor_workspace_id), f"company-source-restart:{receipt.request_hash}"))
        return self._start_from_predecessor(
            predecessor, data, run, state, actor=actor, request_id=request_id,
            odoo_connection_mode=state.odoo_connection_mode.value,
            odoo_base_url=state.odoo_base_url, odoo_database=state.odoo_database,
            intended_applications=tuple(state.intended_applications),
            intended_models=tuple(state.intended_models),
            resume_accepted_company=True,
        )

    def _start_from_predecessor(
        self, predecessor: MigrationWorkspace, predecessor_data: DataVersion,
        predecessor_run: MigrationRun, predecessor_state: WorkspaceState, *,
        actor: Actor, request_id: str, odoo_connection_mode: str,
        odoo_base_url: str, odoo_database: str, intended_applications: tuple[str, ...],
        intended_models: tuple[str, ...] | None,
        resume_accepted_company: bool = False,
    ) -> OdooSourceSuccessor:
        if predecessor_state.source_mode is not SourceMode.ODOO:
            raise MigrationFoundationError(
                "Only an Odoo-source workspace can start an Odoo source successor"
            )
        if predecessor_data.state is not DataVersionState.FROZEN:
            raise MigrationFoundationError(
                "Only accepted Odoo source data requires a successor DataVersion"
            )
        if (
            predecessor_data.purpose is not DataVersionPurpose.AUTHORING
            or predecessor_run.purpose is not MigrationRunPurpose.AUTHORING
        ):
            raise MigrationFoundationError(
                "Only an Authoring Odoo source can restart from Source data"
            )

        project = self.projects.get(predecessor.project_id, actor=actor)
        data_version = self._data_version(
            project,
            predecessor_data,
            operation_id=self._child_operation(request_id, "source-data-version"),
            actor=actor,
        )
        package = self.source_packages.repository.get_source_package(
            data_version.data_version_id
        )
        if package is None:
            self.source_packages.replace_draft(
                DataVersionSourcePackage(
                    data_version_id=data_version.data_version_id,
                    project_id=project.project_id,
                    revision=1,
                    origin=SourcePackageOrigin.ODOO,
                    state=SourcePackageState.DRAFT,
                    files=(),
                    catalogs=(),
                    configurations=(),
                    datasets=(),
                    updated_at=datetime.now(UTC),
                ),
                actor=actor,
                expected_package_revision=None,
            )
        elif (
            package.origin is not SourcePackageOrigin.ODOO
            or package.state is not SourcePackageState.DRAFT
        ):
            if resume_accepted_company and package.company_acceptance is not None:
                return self._resume_company_successor(
                    project, predecessor_data, data_version, package,
                    request_id=request_id, actor=actor,
                )
            raise MigrationFoundationError(
                "The successor source package is not an editable Odoo package"
            )

        project = self.projects.get(project.project_id, actor=actor)
        run = self._run(
            project,
            data_version,
            operation_id=self._child_operation(request_id, "source-run"),
            actor=actor,
        )
        project = self.projects.get(project.project_id, actor=actor)
        workspace = self._workspace(
            project,
            data_version,
            run,
            operation_id=self._child_operation(request_id, "source-workspace"),
            actor=actor,
        )
        try:
            workspace_state = self.workspace_states.repository.get(
                workspace.workspace_id
            )
        except WorkspaceStateNotFoundError:
            workspace_state = self.workspace_states.provision_migration_workspace(
                workspace.workspace_id,
                actor=actor,
                name=workspace.display_name,
                source_system=predecessor_state.source_system,
                source_mode=SourceMode.ODOO,
                data_classification=project.data_classification.value,
                retention_days=project.retention_days,
            )
        if self.workspace_states.target_update_changes(
            workspace.workspace_id,
            actor=actor,
            expected_revision=workspace_state.revision,
            odoo_connection_mode=odoo_connection_mode,
            odoo_base_url=odoo_base_url,
            odoo_database=odoo_database,
            intended_applications=intended_applications,
            intended_models=intended_models,
        ):
            workspace_state = self.workspace_states.update_target(
                workspace.workspace_id,
                actor=actor,
                expected_revision=workspace_state.revision,
                odoo_connection_mode=odoo_connection_mode,
                odoo_base_url=odoo_base_url,
                odoo_database=odoo_database,
                intended_applications=intended_applications,
                intended_models=intended_models,
            )
        return OdooSourceSuccessor(
            project=self.projects.get(project.project_id, actor=actor),
            data_version=self.data_versions.get(
                data_version.data_version_id,
                actor=actor,
            ),
            run=self.runs.get(run.migration_run_id, actor=actor),
            workspace=self.workspaces.get(workspace.workspace_id, actor=actor),
            workspace_state=workspace_state,
        )

    def _resume_company_successor(
        self, project: MigrationProject, predecessor: DataVersion, data: DataVersion,
        package: DataVersionSourcePackage, *, request_id: str, actor: Actor,
    ) -> OdooSourceSuccessor:
        """Reopen a refresh already frozen before it was appended to the saved set."""
        reader = self.company_source_state_reader
        receipt = package.company_acceptance
        if (
            reader is None or receipt is None
            or data.project_id != project.project_id
            or data.parent_data_version_id != predecessor.data_version_id
            or data.source_package_hash != receipt.package_hash
            or data.state is not DataVersionState.FROZEN
            or package.state is not SourcePackageState.FROZEN
        ):
            raise MigrationFoundationError("Review the exact accepted refresh source")
        package.require_company_acceptance(receipt)
        run_intent = self.runs.repository.get_operation_intent(self._child_operation(request_id, "source-run"))
        workspace_intent = self.workspaces.repository.get_operation_intent(self._child_operation(request_id, "source-workspace"))
        if (
            run_intent.project_id != project.project_id
            or workspace_intent.project_id != project.project_id
            or run_intent.kind is not MigrationOperationKind.MIGRATION_RUN_CREATE
            or workspace_intent.kind is not MigrationOperationKind.MIGRATION_WORKSPACE_CREATE
            or run_intent.state is not MigrationOperationState.COMMITTED
            or workspace_intent.state is not MigrationOperationState.COMMITTED
            or workspace_intent.owner_id != receipt.source_workspace_id
        ):
            raise MigrationFoundationError("The accepted refresh successor changed")
        workspace = self.workspaces.get(receipt.source_workspace_id, actor=actor)
        run = self.runs.get(run_intent.owner_id, actor=actor)
        if (
            workspace.project_id != project.project_id or run.project_id != project.project_id
            or workspace.data_version_id != data.data_version_id or run.data_version_id != data.data_version_id
            or workspace.migration_run_id != run.migration_run_id
        ):
            raise MigrationFoundationError("The accepted refresh owner changed")
        return OdooSourceSuccessor(
            project=project, data_version=data, run=run, workspace=workspace,
            workspace_state=reader(workspace.workspace_id, accepted_receipt=receipt),
        )

    @staticmethod
    def _child_operation(request_id: str, name: str) -> str:
        return str(uuid5(UUID(request_id), name))

    def _data_version(
        self,
        project: MigrationProject,
        predecessor: DataVersion,
        *,
        operation_id: str,
        actor: Actor,
    ) -> DataVersion:
        repository = self.data_versions.repository
        try:
            intent = repository.get_operation_intent(operation_id)
        except MigrationNotFoundError:
            return self.data_versions.create(
                project.project_id,
                actor=actor,
                expected_workspace_revision=project.optimistic_revision,
                purpose=DataVersionPurpose.AUTHORING,
                label=f"{project.display_name} authoring data",
                parent_data_version_id=predecessor.data_version_id,
                operation_id=operation_id,
            )
        if intent.state is MigrationOperationState.COMMITTED:
            return repository.get_data_version(intent.owner_id)
        return repository.resume_data_version_creation(operation_id, actor=actor)

    def _run(
        self,
        project: MigrationProject,
        data_version: DataVersion,
        *,
        operation_id: str,
        actor: Actor,
    ) -> MigrationRun:
        repository = self.runs.repository
        try:
            intent = repository.get_operation_intent(operation_id)
        except MigrationNotFoundError:
            return self.runs.create(
                project.project_id,
                actor=actor,
                expected_workspace_revision=project.optimistic_revision,
                data_version_id=data_version.data_version_id,
                purpose=MigrationRunPurpose.AUTHORING,
                label=f"{project.display_name} authoring run",
                operation_id=operation_id,
            )
        if intent.state is MigrationOperationState.COMMITTED:
            return repository.get_migration_run(intent.owner_id)
        return repository.resume_migration_run_creation(operation_id, actor=actor)

    def _workspace(
        self,
        project: MigrationProject,
        data_version: DataVersion,
        run: MigrationRun,
        *,
        operation_id: str,
        actor: Actor,
    ) -> MigrationWorkspace:
        repository = self.workspaces.repository
        try:
            intent = repository.get_operation_intent(operation_id)
        except MigrationNotFoundError:
            return self.workspaces.create(
                project.project_id,
                actor=actor,
                expected_workspace_revision=project.optimistic_revision,
                data_version_id=data_version.data_version_id,
                migration_run_id=run.migration_run_id,
                display_name=f"{project.display_name} source restart",
                operation_id=operation_id,
            )
        if intent.state is MigrationOperationState.COMMITTED:
            return repository.get_migration_workspace(intent.owner_id)
        return repository.resume_migration_workspace_creation(
            operation_id,
            actor=actor,
        )


def odoo_source_restart_request_id(
    workspace_id: str,
    *,
    workspace_revision: int,
    odoo_connection_mode: str,
    odoo_base_url: str,
    odoo_database: str,
    intended_applications: tuple[str, ...],
    intended_models: tuple[str, ...] | None,
) -> str:
    """Derive one retry-stable command ID from the submitted source change."""

    workspace_id = require_uuid(workspace_id, "workspace_id")
    payload_hash = content_hash(
        {
            "intended_applications": intended_applications,
            "intended_models": intended_models,
            "odoo_base_url": odoo_base_url.strip(),
            "odoo_connection_mode": odoo_connection_mode.strip(),
            "odoo_database": odoo_database.strip(),
            "workspace_revision": workspace_revision,
        }
    )
    return str(
        uuid5(
            UUID(workspace_id),
            f"odoo-source-restart:{payload_hash}",
        )
    )
