"""Bounded application read model for shared workflow navigation."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol

from impodo.application.workspace.execution.navigation import ExecutionNavigationState
from impodo.application.workspace.execution.preview import (
    ExecutionNavigationPreview,
)
from impodo.application.workspace.execution.service import (
    ExecutionService,
)
from impodo.application.workspace.source_readiness import (
    SourceReadinessFacts,
    SourceStageReadiness,
    assess_source_stage_readiness,
)
from impodo.domain.execution.models import ExecutionRowStatus
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.workbench import (
    SourceMode,
    TransferEvidenceChecks,
    WorkspaceState,
)


@dataclass(frozen=True, slots=True)
class TransferNavigationProgress:
    """Display facts for one saved transfer. Reads still check source, destination and expiry."""

    workspace_id: str
    selection_hash: str
    schema_hash: str
    match_present: bool
    order_present: bool
    review_present: bool
    match_ready: bool
    order_ready: bool
    review_current: bool
    review_approved: bool
    preflight_current: bool
    preflight_ready: bool
    expires_at: datetime | None
    match_contract_version: int | None = None
    review_contract_version: int | None = None

    @classmethod
    def from_workspace(cls, workspace: WorkspaceState) -> TransferNavigationProgress:
        """Use the same chain checks as the full transfer commands at publication."""

        match = workspace.destination_match_plan
        approval = workspace.transfer_review_approval
        checks = TransferEvidenceChecks(
            workspace, match.source_selection_hash if match else "",
            match.source_schema_hash if match else "",
            approval.approved_at if approval else datetime.now(UTC),
        )
        return cls(
            workspace_id=workspace.workspace_id,
            selection_hash=checks.source_selection_hash,
            schema_hash=checks.source_schema_hash,
            match_present=match is not None,
            order_present=workspace.transfer_order_plan is not None,
            review_present=workspace.transfer_review_package is not None,
            match_ready=checks.destination_match_ready,
            order_ready=checks.transfer_order_ready,
            review_current=checks.transfer_review_current,
            review_approved=checks.transfer_review_approved,
            preflight_current=checks.transfer_preflight_current,
            preflight_ready=checks.transfer_preflight_ready,
            expires_at=approval.export_approval.expires_at if approval else None,
            match_contract_version=match.contract_version if match else None,
            review_contract_version=(
                workspace.transfer_review_package.contract_version
                if workspace.transfer_review_package else None
            ),
        )


@dataclass(frozen=True, slots=True)
class ProjectLoadOutcome:
    """Destination and compact journal counts for one run on the project overview."""

    database: str
    company_name: str
    verified_at: datetime | None
    journal_counts: tuple[tuple[ExecutionRowStatus, int], ...] = ()

    @property
    def detail(self) -> str:
        """Describe journal receipts separately from the read-back result."""

        if not self.journal_counts:
            return ""
        counts = dict(self.journal_counts)
        def count(status: ExecutionRowStatus) -> int:
            return counts.get(status, 0)

        parts = [
            f"{count(ExecutionRowStatus.COMMITTED):,} written",
            f"{count(ExecutionRowStatus.FAILED):,} rejected",
            f"{count(ExecutionRowStatus.PLANNED) + count(ExecutionRowStatus.BLOCKED):,} not attempted",
        ]
        for amount, label in (
            (count(ExecutionRowStatus.IN_FLIGHT) + count(ExecutionRowStatus.OUTCOME_UNKNOWN), "outcome uncertain"),
            (count(ExecutionRowStatus.PARTIALLY_APPLIED), "partially applied"),
            (count(ExecutionRowStatus.RETRY_READY), "awaiting retry"),
        ):
            if amount:
                parts.append(f"{amount:,} {label}")
        return " · ".join(parts)


@dataclass(frozen=True, slots=True)
class WorkspaceNavigationFacts:
    """Scalar and identifier-only evidence needed by the navigation presenter."""

    workspace_id: str
    source_selection_hash: str = ""
    source_configuration_count: int = 0
    selected_source_configuration_count: int = 0
    derived_rules_present: bool = False
    odoo_model_catalog_present: bool = False
    schema_present: bool = False
    schema_attention: bool = False
    schema_content_hash: str = ""
    schema_models: tuple[str, ...] = ()
    capture_models: tuple[str, ...] = ()
    governance_present: bool = False
    mapping_complete: bool = False
    staging_run_id: str = ""
    resolution_status: str = ""
    resolution_staging_run_id: str = ""
    quality_run_id: str = ""
    quality_staging_run_id: str = ""
    normalization_run_id: str = ""
    normalization_staging_run_id: str = ""
    normalization_quality_run_id: str = ""
    normalization_status: str = ""
    normalization_decision_count: int = 0
    normalization_reviewed_count: int = 0
    workflow_issue_must_fix_count: int = 0
    workflow_issue_review_count: int = 0
    preflight_status: str = ""
    execution_state: ExecutionNavigationState | None = None
    transfer_progress: TransferNavigationProgress | None = None
    transfer_execution_run_id: str = ""
    transfer_reconciliation_status: str = ""
    active_preparation_job_id: str = ""
    active_load_job_id: str = ""
    execution_preview: ExecutionNavigationPreview | None = None
    project_load_outcome: ProjectLoadOutcome | None = None

    @property
    def source_complete(self) -> bool:
        """Tell navigation whether a frozen source selection exists.

        Called by the navigation presenter and stage-gating templates; it is a
        display-level fact, not proof that source data is fit for preparation.
        """
        return bool(self.source_selection_hash)

    @property
    def schema_complete(self) -> bool:
        """Tell navigation whether both schema capture and governance exist.

        Called by the navigation presenter. It deliberately does not inspect
        mapping completeness, because schema and mapping have separate gates.
        """
        return self.schema_present and self.governance_present

    @property
    def normalization_frozen(self) -> bool:
        """Expose whether the normalization decision set is immutable.

        Called by stage navigation and readiness presentation; the
        normalization service remains responsible for state transitions.
        """
        return self.normalization_status == "FROZEN"

    @property
    def normalization_decisions_left(self) -> int:
        """Return the non-negative remaining manager-review count.

        Called by navigation presentation to show progress. The count is
        derived from persisted facts and never changes workflow state.
        """
        return max(
            0,
            self.normalization_decision_count - self.normalization_reviewed_count,
        )


@dataclass(frozen=True, slots=True)
class WorkspaceNavigationSnapshot:
    """Workspace state and navigation facts read under one storage snapshot."""

    workspace_state: WorkspaceState
    facts: WorkspaceNavigationFacts


class WorkspaceNavigationRepository(Protocol):
    """Read compact navigation facts without performing workflow decisions."""

    def get_source_readiness_inputs(
        self, workspace_id: str,
    ) -> tuple[SourceMode, SourceReadinessFacts]:
        """Read the source mode and frozen evidence needed to enter downstream stages."""
        ...

    def get(self, workspace_id: str) -> WorkspaceNavigationFacts:
        """Read facts for ``WorkspaceNavigationQueryService.get``.

        This compatibility read need not share a transaction with the
        workbench state; page composition should prefer ``get_snapshot``.
        """
        ...

    def get_project_load_outcome(
        self, workspace_id: str, run_id: str, *, company_binding_hash: str,
        read_context_hash: str, include_counts: bool,
    ) -> ProjectLoadOutcome | None:
        """Read the named journal and exact company for the selected result only."""
        ...

    def get_snapshot(self, workspace_id: str) -> WorkspaceNavigationSnapshot:
        """Read state and facts consistently for ``get_for_workspace``."""
        ...


class ActiveJob(Protocol):
    """Expose the stable identity shared by preparation and load jobs."""

    @property
    def job_id(self) -> str: ...


class ActiveJobReader(Protocol):
    def active(self, workspace_id: str) -> ActiveJob | None:
        """Return the in-flight job used to enrich navigation, if any."""
        ...


class WorkspaceNavigationQueryService:
    """Combine one durable read with bounded in-memory job state."""

    def __init__(
        self,
        repository: WorkspaceNavigationRepository,
        execution: ExecutionService,
        *,
        preparation_jobs: ActiveJobReader | None = None,
        load_jobs: ActiveJobReader | None = None,
    ) -> None:
        self.repository = repository
        self.execution = execution
        self.preparation_jobs = preparation_jobs
        self.load_jobs = load_jobs

    def get(
        self,
        workspace_state: WorkspaceState,
        *,
        actor: Actor,
    ) -> WorkspaceNavigationFacts:
        """Enrich already-read workbench state with live job and load facts.

        Compatibility callers that already hold ``WorkspaceState`` use this
        method. New page routes call ``get_for_workspace`` so the durable state
        and facts come from one repository snapshot.
        """
        facts = self.repository.get(workspace_state.workspace_id)
        return self._with_runtime_facts(facts, workspace_state, actor=actor)

    def get_for_workspace(
        self,
        workspace_id: str,
        *,
        actor: Actor,
    ) -> WorkspaceNavigationSnapshot:
        """Read Overview state and navigation facts through one connection."""

        snapshot = self.repository.get_snapshot(workspace_id)
        return replace(
            snapshot,
            facts=self._with_runtime_facts(
                snapshot.facts,
                snapshot.workspace_state,
                actor=actor,
            ),
        )

    def get_source_readiness(self, workspace_id: str) -> SourceStageReadiness:
        """Read the authoritative source gate under one storage snapshot."""

        source_mode, facts = self.repository.get_source_readiness_inputs(workspace_id)
        return assess_source_stage_readiness(source_mode, facts)

    def _with_runtime_facts(
        self,
        facts: WorkspaceNavigationFacts,
        workspace_state: WorkspaceState,
        *,
        actor: Actor,
    ) -> WorkspaceNavigationFacts:
        preparation_job = (
            self.preparation_jobs.active(workspace_state.workspace_id)
            if self.preparation_jobs is not None
            else None
        )
        load_job = (
            self.load_jobs.active(workspace_state.workspace_id)
            if self.load_jobs is not None
            else None
        )
        preview = (
            self.execution.navigation_preview(
                facts.execution_state,
                workspace_state=workspace_state,
                actor=actor,
            )
            if facts.execution_state is not None
            else None
        )
        return replace(
            facts,
            active_preparation_job_id=(
                str(preparation_job.job_id) if preparation_job is not None else ""
            ),
            active_load_job_id=(
                str(load_job.job_id) if load_job is not None else ""
            ),
            execution_preview=preview,
        )
