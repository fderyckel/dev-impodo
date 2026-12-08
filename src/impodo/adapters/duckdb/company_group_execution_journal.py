"""Materialize the claimed child journal through the existing workspace engine."""

from __future__ import annotations

from impodo.application.data_version.company_group_execution_contracts import (
    CompanyChildExecutionClaim,
    CompanyGroupExecutionRequest,
)
from impodo.domain.execution.models import ExecutionRun
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.workbench import WorkspaceState

from .company_group_execution_repository import DuckDbCompanyGroupExecutionRepository
from .execution_repository import ExecutionRepository
from .migration_workspace_engine_database import MigrationWorkspaceEngineDatabase
from .migration_workspace_state_repository import MigrationWorkspaceStateRepository


class DuckDbCompanyGroupExecutionJournal:
    """One exact explicit group entry into the existing child journal, no ordinary report."""

    def __init__(
        self,
        registry: DuckDbCompanyGroupExecutionRepository,
        workspaces: MigrationWorkspaceStateRepository,
    ) -> None:
        self._registry = registry
        self._workspaces = workspaces
        self._database = MigrationWorkspaceEngineDatabase(registry.foundation.database)

    def start(
        self,
        request: CompanyGroupExecutionRequest,
        claim: CompanyChildExecutionClaim,
        workspace: WorkspaceState,
        run: ExecutionRun,
        *,
        actor: Actor,
    ) -> ExecutionRepository:
        def require_admission() -> None:
            self._registry.require_child(request, claim, actor=actor)

        # The initializer invokes this admission before touching the child.
        # The shared journal repeats it after workbench initialization.
        # Avoid an identical just-before-initializer registry read.
        self._workspaces.initialize_group_child_workbench(
            workspace, actor=actor, require_admission=require_admission
        )

        def authorize(
            observed: CompanyChildExecutionClaim, candidate: ExecutionRun, owner: Actor
        ) -> None:
            if observed != claim or candidate != run or owner != actor:
                raise ValueError("Company journal admission changed")
            require_admission()

        journal = ExecutionRepository(
            self._database, company_journal_admission=authorize
        )
        journal.start_company_child_run(
            claim.workspace_id, run, actor=actor, claim=claim
        )
        return journal

    def get_run(self, claim: CompanyChildExecutionClaim) -> ExecutionRun | None:
        directory = self._database.workspace_directory(claim.workspace_id)
        if not (directory / "workspace-engine.duckdb").is_file():
            return None
        return ExecutionRepository(self._database).get_run(
            claim.workspace_id, claim.execution_run_id
        )
