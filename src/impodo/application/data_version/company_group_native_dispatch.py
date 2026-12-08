"""Dispatch one admitted scalar company group through the existing shared writer."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationMatchingAdmissionService,
)
from impodo.application.data_version.company_group_compiled_contracts import (
    CompanyCompiledDraftReceipt,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.application.data_version.company_group_execution_contracts import (
    CompanyChildExecutionClaim,
    CompanyGroupExecutionRequest,
)
from impodo.application.data_version.company_group_execution_service import (
    CompanyGroupExecutionService,
    CompanyGroupExecutionStatus,
    PreparedCompanyChildExecution,
    PreparedCompanyGroupExecution,
    planned_company_attempts,
    require_current_company_crosswalk,
)
from impodo.application.data_version.company_group_native_plan import (
    require_current_company_direct_memberships,
)
from impodo.application.data_version.company_group_native_probe import (
    CompanyNativeExecutionGateway,
)
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.shared.secrets import SecretStoreError
from impodo.application.workspace.execution.identity_resolution import (
    identity_cache_key,
)
from impodo.application.workspace.execution.journal import ExecutionJournalRepository
from impodo.application.workspace.execution.progress import ExecutionProgressPublisher
from impodo.application.workspace.execution.reconciliation import NativeReadbackVerifier
from impodo.application.workspace.execution.writer import LoadWriter
from impodo.domain.execution.models import ExecutionRun, ExecutionRunStatus
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution.odoo_write import (
    OdooWriteAdmission,
    OdooWriteExecutor,
    OdooWriteOutcomeUnknown,
    OdooWriteRejected,
)
from impodo.domain.execution_snapshot import ExecutionRow
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo_database_binding import OdooDatabaseBindingError
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    utc_now,
)
from impodo.domain.reconciliation import ReconciliationRun, ReconciliationRunStatus
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Actor, AuthorizationError
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import WorkspaceState, WorkspaceStateError

_SCOPE_CHECK_ERRORS = (
    MigrationFoundationError,
    WorkspaceError,
    WorkspaceStateError,
    AuthorizationError,
    OdooDatabaseBindingError,
    SecretStoreError,
)


class CompanyDispatchRepository(Protocol):
    def begin(
        self,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
        request: CompanyGroupExecutionRequest,
        *,
        actor: Actor,
    ) -> None: ...
    def record_child_result(
        self,
        request: CompanyGroupExecutionRequest,
        claim: CompanyChildExecutionClaim,
        run: ExecutionRun,
        verification: ReconciliationRun,
        *,
        actor: Actor,
        recovery: bool = False,
    ) -> None: ...
    def require_child(
        self,
        request: CompanyGroupExecutionRequest,
        claim: CompanyChildExecutionClaim,
        *,
        actor: Actor,
    ) -> None: ...


class CompanyChildJournal(Protocol):
    def start(
        self,
        request: CompanyGroupExecutionRequest,
        claim: CompanyChildExecutionClaim,
        workspace: WorkspaceState,
        run: ExecutionRun,
        *,
        actor: Actor,
    ) -> ExecutionJournalRepository: ...
    def get_run(self, claim: CompanyChildExecutionClaim) -> ExecutionRun | None: ...


@dataclass(frozen=True, slots=True)
class CompanyNativeChildResult:
    claim: CompanyChildExecutionClaim
    run: ExecutionRun = field(repr=False)
    verification: ReconciliationRun = field(repr=False)


@dataclass(frozen=True, slots=True)
class CompanyNativeDispatchResult:
    request: CompanyGroupExecutionRequest
    children: tuple[CompanyNativeChildResult, ...]

    @property
    def complete(self) -> bool:
        return tuple(child.claim for child in self.children) == tuple(
            claim for claim in self.request.children if claim.update_count
        ) and all(
            child.verification.status is ReconciliationRunStatus.VERIFIED
            for child in self.children
        )


class _ScopedUpdateOnlyWriter:
    """Fence each admitted native update while the shared writer owns journaling."""

    def __init__(
        self, writer: OdooWriteExecutor, require_current: Callable[[], None],
        child: PreparedCompanyChildExecution,
    ) -> None:
        self.writer = writer
        self.require_current = require_current
        self.child = child
        updates = tuple(row for row in child.plan.rows if row.disposition == "UPDATE")
        self._scoped_rows: dict[tuple[str, int], ExecutionRow] = {}
        self._checked_targets: set[tuple[str, int]] = set()
        if any(row.business_scope for row in updates):
            for row in updates:
                target = (row.target_model, child.identity_cache[identity_cache_key(row)])
                if target in self._checked_targets:
                    raise MigrationConflictError("Company scoped update target is ambiguous")
                self._checked_targets.add(target)
                if row.business_scope:
                    self._scoped_rows[target] = row

    @property
    def target_hash(self) -> str:
        return self.writer.target_hash

    @property
    def scope_hash(self) -> str:
        return self.writer.scope_hash

    def admit_write(self) -> None:
        if isinstance(self.writer, OdooWriteAdmission):
            self.writer.admit_write()
        self.require_current()

    def update_row(self, model: str, record_id: int, values: Mapping[str, Any]) -> None:
        target = (model, record_id)
        if self._checked_targets and target not in self._checked_targets:
            raise OdooWriteRejected("Company update target is outside the reviewed scope")
        row = self._scoped_rows.get(target)
        if row is not None:
            try:
                # A parent key or row can drift after preparation. This
                # additional exact read-only lookup occurs immediately before
                # transport, after the original in-flight journal was made.
                require_current_company_crosswalk(self.child, (row,), self.writer)
                self._require_direct_membership(row)
                # No owner spans the scoped Odoo lookup. Re-fence local
                # authority after these extra reads, before sending a write.
                self.require_current()
            except _SCOPE_CHECK_ERRORS as error:
                raise OdooWriteRejected(
                    "The reviewed company scoped identity or authority changed; check again"
                ) from error
        self.writer.update_row(model, record_id, values)
        if row is not None:
            try:
                if self._require_direct_membership(row):
                    self.require_current()
            except _SCOPE_CHECK_ERRORS as error:
                # The write was sent. A failed independent post-send member
                # or authority check cannot be recorded as a known rejection.
                raise OdooWriteOutcomeUnknown(
                    "The direct company assignment could not be verified after the update; verify the original journal"
                ) from error

    def _require_direct_membership(self, row: ExecutionRow) -> bool:
        if self.child.plan.direct_membership_expectation(row.row_id) is None:
            return False
        reader = self.child.membership_reader
        if reader is None:
            raise MigrationConflictError("The scoped company membership reader is unavailable")
        return require_current_company_direct_memberships(
            self.child.plan, (row,), self.child.identity_cache, reader,
        )

    def find_ids(
        self, model: str, domain: Sequence[tuple[str, str, Any]]
    ) -> tuple[int, ...]:
        return self.writer.find_ids(model, domain)

    def find_ids_many(
        self, model: str, domains: Sequence[Sequence[tuple[str, str, Any]]]
    ) -> tuple[tuple[int, ...], ...]:
        return self.writer.find_ids_many(model, domains)

    def create_rows(
        self, model: str, values: Sequence[Mapping[str, Any]]
    ) -> tuple[int, ...]:
        raise OdooWriteRejected("Company native creation is not qualified")

    def load_create_rows(
        self,
        model: str,
        values: Sequence[Mapping[str, Any]],
        external_ids: Sequence[str],
    ) -> tuple[int, ...]:
        raise OdooWriteRejected("Company native creation is not qualified")

    def update_rows(
        self, model: str, record_ids: Sequence[int], values: Mapping[str, Any]
    ) -> None:
        raise OdooWriteRejected("Company bulk updates are not qualified")

    def read_projected_ids(
        self,
        model: str,
        identifiers: Sequence[int],
        projection_field: str,
        target_model: str,
    ) -> tuple[int, ...]:
        raise OdooWriteRejected("Company projected relationships are not qualified")


class CompanyGroupNativeDispatcher:
    """One explicit fresh dispatch; never retry an uncertain native packet automatically."""

    def __init__(
        self,
        preparation: CompanyGroupExecutionService,
        repository: CompanyDispatchRepository,
        journal: CompanyChildJournal,
        admission: CompanyDestinationMatchingAdmissionService,
        gateway: CompanyNativeExecutionGateway,
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self._preparation = preparation
        self._repository = repository
        self._journal = journal
        self._admission = admission
        self._gateway = gateway
        self._run_local = local_operation or direct_local_operation

    def current_status(
        self,
        project_id: str,
        group_id: str,
        *,
        actor: Actor,
        expected_draft_revision: int,
    ) -> CompanyGroupExecutionStatus:
        """Inspect the durable original dispatch, without probing or writing Odoo."""
        return self._preparation.current_status(
            project_id,
            group_id,
            actor=actor,
            expected_draft_revision=expected_draft_revision,
        )

    def execute(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        preflight_operation_id: str,
        expected_preflight_hash: str,
        expected_approval_hash: str,
    ) -> CompanyNativeDispatchResult:
        prepared = self._preparation.prepare(
            inputs,
            mapping,
            actor=actor,
            group_id=group_id,
            expected_draft_revision=expected_draft_revision,
            preflight_operation_id=preflight_operation_id,
            expected_preflight_hash=expected_preflight_hash,
            expected_approval_hash=expected_approval_hash,
        )

        def begin():
            self._admission.assert_current(prepared.destination, actor=actor)
            self._repository.begin(
                prepared.draft, prepared.compilation, prepared.request, actor=actor
            )

        self._run_local(begin)
        results = []
        for child in prepared.children:
            claim, plan = child.claim, child.plan
            if not claim.update_count:
                continue

            def require_current(claim=claim):
                def fence():
                    prepared.request.approval.preflight.require_fresh(at=utc_now())
                    self._admission.assert_current(prepared.destination, actor=actor)
                    self._repository.require_child(prepared.request, claim, actor=actor)

                self._run_local(fence)

            require_current()
            scope = execution_api_scope(plan)
            executor = self._gateway.writer(
                child.workspace, prepared.destination.credential.secret, scope
            )
            if (
                executor.target_hash != plan.read_identity.target_hash
                or executor.scope_hash != claim.scope_hash
            ):
                raise MigrationConflictError(
                    "Company native writer is outside the checked child scope"
                )
            attempts = planned_company_attempts(plan, child.identity_cache)
            run = ExecutionRun(
                claim.execution_run_id,
                claim.workspace_id,
                claim.plan_hash,
                claim.root_hash,
                preflight_operation_id,
                executor.target_hash,
                child.workspace.odoo_database,
                1,
                ExecutionRunStatus.RUNNING,
                utc_now(),
                actor.identity.display_name,
                None,
                attempts,
                prepared.destination.credential.binding_hash,
                claim.write_principal_hash,
                claim.write_permission_hash,
                claim.write_context_hash,
            )
            journal = self._run_local(
                lambda claim=claim, workspace=child.workspace, run=run: (
                    self._journal.start(
                        prepared.request, claim, workspace, run, actor=actor
                    )
                )
            )
            run = LoadWriter(journal, None, local_operation=self._run_local).run(
                child.workspace,
                plan,
                run,
                _ScopedUpdateOnlyWriter(executor, require_current, child),
                actor,
                identity_cache=child.identity_cache,
                progress=ExecutionProgressPublisher(run, None, row_interval=1),
            )
            result = self._verify_child(prepared, child, actor, run=run)
            if result is None:
                raise MigrationConflictError("Company dispatch journal disappeared")
            results.append(result)
            if (
                result.verification.status is not ReconciliationRunStatus.VERIFIED
                or result.run.status is not ExecutionRunStatus.COMPLETED
            ):
                break
        return CompanyNativeDispatchResult(prepared.request, tuple(results))

    def recover(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        expected_approval_hash: str,
    ) -> CompanyNativeDispatchResult:
        """Verify original child journals after restart; never send a new native write."""
        prepared = self._preparation.reopen(
            inputs,
            mapping,
            actor=actor,
            group_id=group_id,
            expected_draft_revision=expected_draft_revision,
            expected_approval_hash=expected_approval_hash,
        )
        results = []
        for child in prepared.children:
            if not child.claim.update_count:
                continue
            result = self._verify_child(
                prepared, child, actor, recovery=True,
            )
            if result is None:
                # An intent can survive a crash before journal creation; the
                # absence is not an authorization to replay the load.
                break
            results.append(result)
        return CompanyNativeDispatchResult(prepared.request, tuple(results))

    def _verify_child(
        self,
        prepared: PreparedCompanyGroupExecution,
        child: PreparedCompanyChildExecution,
        actor: Actor,
        *,
        run: ExecutionRun | None = None,
        recovery: bool = False,
    ) -> CompanyNativeChildResult | None:
        """Independently read back the original journal; never infer a commit from transport."""
        claim, plan = child.claim, child.plan

        def admit_readback() -> ExecutionRun | None:
            original = self._journal.get_run(claim) if recovery else run
            if original is not None:
                self._admission.assert_current(prepared.destination, actor=actor)
            return original

        admitted_run = self._run_local(admit_readback)
        if admitted_run is None:
            return None
        run = admitted_run
        scope = execution_api_scope(plan)
        probe = self._gateway.probe(
            child.workspace, prepared.destination.credential.secret, scope
        )
        # Even a read-only recovery must prove the original journal rows and
        # destination read/write authority. The mutable attempt status and
        # transport receipts may differ, but no identity or field mask may.
        planned = planned_company_attempts(plan, child.identity_cache)
        if (
            run.run_id != claim.execution_run_id
            or run.workspace_id != claim.workspace_id
            or run.snapshot_hash != claim.plan_hash
            or run.snapshot_root_hash != claim.root_hash
            or run.preflight_run_id
            != prepared.request.approval.preflight.request.operation_id
            or run.target_database != child.workspace.odoo_database
            or run.target_hash != plan.read_identity.target_hash
            or (
                run.write_principal_hash,
                run.write_permission_hash,
                run.write_context_hash,
            )
            != (
                claim.write_principal_hash,
                claim.write_permission_hash,
                claim.write_context_hash,
            )
            or len(run.rows) != len(planned)
            or tuple(
                (
                    row.row_id,
                    row.dataset,
                    row.source_row,
                    row.target_model,
                    row.operation,
                    row.field_names,
                    row.proposed_external_id,
                    row.odoo_id,
                    row.schedule_component,
                )
                for row in run.rows
            )
            != tuple(
                (
                    row.row_id,
                    row.dataset,
                    row.source_row,
                    row.target_model,
                    row.operation,
                    row.field_names,
                    row.proposed_external_id,
                    row.odoo_id,
                    row.schedule_component,
                )
                for row in planned
            )
            or content_hash(child.identity_cache) != claim.identity_crosswalk_hash
            or replace(probe.read_identity, observed_at=plan.read_identity.observed_at)
            != plan.read_identity
            or probe.lookup.target_hash != plan.read_identity.target_hash
            or probe.lookup.scope_hash != scope.semantic_hash
        ):
            raise MigrationConflictError(
                "Company verification journal or native authority changed"
            )
        updates = tuple(row for row in plan.rows if row.disposition == "UPDATE")
        require_current_company_crosswalk(child, updates, probe.lookup)
        require_current_company_direct_memberships(
            plan, updates, child.identity_cache, probe.reader,
        )
        verification = NativeReadbackVerifier().verify_native_plan(
            run,
            child.plan,
            probe.reader,
            actor,
            write_identity=probe.write_identity,
            write_credential_binding_hash=prepared.destination.credential.binding_hash,
        )
        def record() -> None:
            # Complete the post-transport authority fence and durable receipt
            # inside one local owner scope. Both happen after remote I/O.
            self._admission.assert_current(prepared.destination, actor=actor)
            self._repository.record_child_result(
                prepared.request, claim, admitted_run, verification, actor=actor,
                recovery=recovery,
            )

        self._run_local(record)
        return CompanyNativeChildResult(claim, admitted_run, verification)
