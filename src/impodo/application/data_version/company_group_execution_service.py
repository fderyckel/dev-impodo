"""Independently recheck approved group-native plans and bind original child journals."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Protocol

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationMatchingAdmission,
    CompanyDestinationMatchingAdmissionService,
)
from impodo.application.data_version.company_group_approval_contracts import (
    CompanyGroupApprovalReceipt,
)
from impodo.application.data_version.company_group_approval_service import (
    CompanyGroupApprovalService,
)
from impodo.application.data_version.company_group_compiled_contracts import (
    CompanyCompiledDraftReceipt,
)
from impodo.application.data_version.company_group_compiled_publication import (
    CompanyCompiledDraftPublication,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftAuthority,
    CompanyGroupDraftRevision,
)
from impodo.application.data_version.company_group_draft_service import (
    CompanyGroupDraftService,
    CompanyGroupDraftView,
)
from impodo.application.data_version.company_group_execution_contracts import (
    CompanyChildExecutionClaim,
    CompanyGroupExecutionRequest,
)
from impodo.application.data_version.company_group_native_plan import (
    CompanyChildNativePlan,
    require_current_company_direct_memberships,
    restore_company_child_native_plan,
)
from impodo.application.data_version.company_group_native_probe import (
    CompanyNativeProbeGateway,
)
from impodo.application.data_version.company_group_preflight import (
    CompanyGroupPreflightService,
)
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.application.workspace.execution.identity_resolution import (
    identity_cache_key,
    resolve_identity_crosswalk,
)
from impodo.application.workspace.execution.service import require_scoped_write_identity
from impodo.domain.execution.identity import portable_key
from impodo.domain.execution.models import ExecutionRowAttempt
from impodo.domain.execution.odoo_readback import OdooReadbackReader
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution.odoo_write import OdooIdentityLookup
from impodo.domain.execution_snapshot import ExecutionRow
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    require_revision,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.workbench import (
    WorkspaceState,
    transfer_destination_workspace,
)


@dataclass(frozen=True, slots=True)
class CompanyGroupExecutionStatus:
    """Original durable journal coverage only, never an execution grant."""

    stage: str | None = None
    approval_hash: str | None = None
    total_children: int = 0
    verified_children: int = 0


class CompanyGroupExecutionRepository(Protocol):
    def current_status(
        self, draft: CompanyGroupDraftRevision, *, actor: Actor,
    ) -> CompanyGroupExecutionStatus: ...

    def reopen(
        self,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
        *,
        expected_approval_hash: str,
        actor: Actor,
    ) -> CompanyGroupExecutionRequest: ...
    def reserve(
        self,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
        request: CompanyGroupExecutionRequest,
        *,
        actor: Actor,
    ) -> CompanyGroupExecutionRequest: ...


def planned_company_attempts(
    plan: CompanyChildNativePlan, identity_cache: dict[str, int]
) -> tuple[ExecutionRowAttempt, ...]:
    """Build the exact shared initial journal rows with independently resolved target IDs."""
    return tuple(
        ExecutionRowAttempt(
            row_id=row.row_id,
            dataset=row.dataset,
            source_row=row.source_row,
            target_model=row.target_model,
            operation=row.disposition,
            field_names=tuple(intent.field for intent in row.fields),
            proposed_external_id="",
            odoo_id=identity_cache[identity_cache_key(row)],
            schedule_component=row.schedule_component,
        )
        for row in plan.rows
        if row.disposition == "UPDATE"
    )


@dataclass(frozen=True, slots=True, repr=False)
class PreparedCompanyChildExecution:
    claim: CompanyChildExecutionClaim
    plan: CompanyChildNativePlan
    workspace: WorkspaceState
    identity_cache: dict[str, int] = field(repr=False)
    # Ephemeral exact scope-bound native reader. Each membership check makes
    # a new read; neither record values nor local database owners are retained.
    membership_reader: OdooReadbackReader | None = field(default=None, repr=False)


def resolve_company_child_crosswalk(
    plan: CompanyChildNativePlan,
    rows: Sequence[ExecutionRow],
    lookup: OdooIdentityLookup,
) -> dict[str, int]:
    """Reuse exact shared identity lookups including direct retained parent bindings."""
    supporting = plan.supporting_identity_rows(rows)
    # The scoped packet subset contains its complete direct parent identity
    # inventory. Avoid rescanning unrelated rows for every scoped update.
    inventory = (*rows, *supporting) if supporting else plan.rows
    return resolve_identity_crosswalk(
        rows,
        {item.dataset: item for item in plan.datasets},
        {(row.dataset, portable_key(row.source_identity)): row for row in inventory},
        lookup,
        required_identity_rows=supporting,
    )


def require_current_company_crosswalk(
    child: PreparedCompanyChildExecution,
    rows: Sequence[ExecutionRow],
    lookup: OdooIdentityLookup,
) -> None:
    """Prove the selected scoped rows and parent IDs still match admitted bindings."""
    scoped = tuple(row for row in rows if row.business_scope)
    if not scoped:
        return
    fresh = resolve_company_child_crosswalk(child.plan, scoped, lookup)
    if any(child.identity_cache.get(key) != value for key, value in fresh.items()):
        raise MigrationConflictError("The reviewed company scoped identities changed")


@dataclass(frozen=True, slots=True, repr=False)
class PreparedCompanyGroupExecution:
    """Actual reauthenticated plans; a reservation alone is never dispatch permission."""

    request: CompanyGroupExecutionRequest
    destination: CompanyDestinationMatchingAdmission = field(repr=False)
    draft: CompanyGroupDraftRevision = field(repr=False)
    compilation: CompanyCompiledDraftReceipt = field(repr=False)
    children: tuple[PreparedCompanyChildExecution, ...] = field(repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class _ExecutionPlanEvidence:
    """One authenticated immutable plan inventory for this synchronous command."""

    view: CompanyGroupDraftView
    compilation: CompanyCompiledDraftReceipt
    plans: tuple[dict[str, object], ...]


class CompanyGroupExecutionService:
    """Prepare one exact all-existing scalar group using common native read ports."""

    def __init__(
        self,
        access: WorkspaceAccessService,
        admission: CompanyDestinationMatchingAdmissionService,
        drafts: CompanyGroupDraftService,
        compiled: CompanyCompiledDraftPublication,
        preflight: CompanyGroupPreflightService,
        approvals: CompanyGroupApprovalService,
        repository: CompanyGroupExecutionRepository,
        probe: CompanyNativeProbeGateway,
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self._access = access
        self._admission = admission
        self._drafts = drafts
        self._compiled = compiled
        self._preflight = preflight
        self._approvals = approvals
        self._repository = repository
        self._probe = probe
        self._run_local = local_operation or direct_local_operation

    def current_status(
        self,
        project_id: str,
        group_id: str,
        *,
        actor: Actor,
        expected_draft_revision: int,
    ) -> CompanyGroupExecutionStatus:
        """Read exact existing journal claims, including expired historical consent."""
        require_revision(expected_draft_revision)

        def read() -> CompanyGroupExecutionStatus:
            self._access.authorization.require(
                actor, Capability.EXPORT_PLAN_EXECUTE, project_id=project_id
            )
            draft = self._drafts.load_revision(project_id, group_id, actor=actor)
            if draft.revision != expected_draft_revision:
                raise MigrationConflictError("Company group execution review changed")
            return self._repository.current_status(draft, actor=actor)

        return self._run_local(read)

    def prepare(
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
        cancellation: CancellationProbe | None = None,
    ) -> PreparedCompanyGroupExecution:
        """Recheck remote drift, permissions and exact ID crosswalk before reserving anything."""
        require_not_cancelled(cancellation)
        project_id = inputs.projection.receipt.acceptance.project_id
        self._access.authorization.require(
            actor, Capability.EXPORT_PLAN_EXECUTE, project_id=project_id
        )
        approval = self._approvals.reopen_approval_for_preflight(
            inputs,
            mapping,
            actor=actor,
            group_id=group_id,
            expected_draft_revision=expected_draft_revision,
            preflight_operation_id=preflight_operation_id,
            expected_preflight_hash=expected_preflight_hash,
        )
        if approval.content_hash != expected_approval_hash:
            raise MigrationConflictError(
                "Company execution approval confirmation changed"
            )
        report = self._preflight.check(
            inputs,
            mapping,
            actor=actor,
            group_id=group_id,
            expected_draft_revision=expected_draft_revision,
            cancellation=cancellation,
        )
        if not report.no_drift:
            raise MigrationConflictError(
                "The approved company destination changed; check again"
            )
        return self._resolve_plans(
            inputs,
            mapping,
            approval,
            actor=actor,
            group_id=group_id,
            expected_draft_revision=expected_draft_revision,
            cancellation=cancellation,
        )

    def reopen(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        expected_approval_hash: str,
    ) -> PreparedCompanyGroupExecution:
        """Reauthenticate original compiled plan and exact current key for read-only recovery."""
        project_id = inputs.projection.receipt.acceptance.project_id
        self._access.authorization.require(
            actor, Capability.EXPORT_PLAN_EXECUTE, project_id=project_id
        )
        evidence = self._load_plan_evidence(
            project_id, group_id, expected_draft_revision, actor
        )
        request = self._run_local(lambda: self._repository.reopen(
            evidence.view.revision,
            evidence.compilation,
            expected_approval_hash=expected_approval_hash,
            actor=actor,
        ))
        return self._resolve_plans(
            inputs,
            mapping,
            request.approval,
            actor=actor,
            group_id=group_id,
            expected_draft_revision=expected_draft_revision,
            cancellation=None,
            original=request,
            evidence=evidence,
        )

    def _load_plan_evidence(
        self, project_id: str, group_id: str, revision: int, actor: Actor,
    ) -> _ExecutionPlanEvidence:
        # Authenticate the protected manifest and every compiled child once;
        # the artifact reads remain outside retained database operations.
        view = self._drafts.load(
            project_id, group_id, actor=actor, revision=revision
        )
        raw_plans: list[dict[str, object]] = []
        compilation = self._compiled.reopen(
            view.revision, actor=actor, consume_plan=raw_plans.append
        )
        return _ExecutionPlanEvidence(view, compilation, tuple(raw_plans))

    def _resolve_plans(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        approval: CompanyGroupApprovalReceipt,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        cancellation: CancellationProbe | None,
        original: CompanyGroupExecutionRequest | None = None,
        evidence: _ExecutionPlanEvidence | None = None,
    ) -> PreparedCompanyGroupExecution:
        project_id = inputs.projection.receipt.acceptance.project_id
        if evidence is None:
            evidence = self._load_plan_evidence(
                project_id, group_id, expected_draft_revision, actor
            )
        view = evidence.view
        draft = view.revision
        if (
            draft.request.acceptance != inputs.projection.receipt.acceptance
            or draft.request.source_archive_coordinator != inputs.archive_coordinator
            or draft.request.projection_hash != inputs.projection.receipt.content_hash
            or draft.request.mapping_hash != mapping.content_hash
        ):
            raise MigrationConflictError("Company execution accepted source or mapping changed")
        admitted = self._admission.admit(inputs, mapping, actor=actor)
        if draft.request.authority != CompanyGroupDraftAuthority.from_admission(
            admitted, odoo_major=mapping.destination_choice.selected.odoo_major
        ):
            raise MigrationConflictError(
                "Company execution destination authority changed"
            )
        compilation = evidence.compilation
        approval.preflight.request.require_draft(draft, compilation)
        contexts = view.manifest.header["contexts"]
        if not isinstance(contexts, list):
            raise MigrationFoundationError("Protected group execution contexts changed")
        operation_id = CompanyGroupExecutionRequest.operation_id_for(approval)
        children = []
        for child, reference, raw_plan, context, company in zip(
            compilation.request.child_receipt.children,
            compilation.request.children,
            evidence.plans,
            contexts,
            mapping.contexts,
            strict=True,
        ):
            require_not_cancelled(cancellation)
            if not isinstance(context, dict):
                raise MigrationFoundationError(
                    "Protected group execution context changed"
                )
            plan = restore_company_child_native_plan(
                draft=draft,
                approval=approval,
                compilation=compilation,
                child=child,
                reference=reference,
                raw_plan=raw_plan,
                context=context,
            )
            if (
                company.destination_context_hash
                != child.projection.destination_context_hash
            ):
                raise MigrationFoundationError(
                    "Company execution child context changed"
                )
            workspace = replace(
                transfer_destination_workspace(
                    replace(
                        admitted.workspace,
                        destination_company=company.destination_company,
                    )
                ),
                workspace_id=child.workspace_id,
            )
            plan.require_direct_membership_scope(
                company.destination_company.company_id
            )
            scope = execution_api_scope(plan)
            identity_cache: dict[str, int] = {}
            membership_reader: OdooReadbackReader | None = None
            principal = permission = context_hash = ""
            if plan.update_count:
                probe = self._probe.probe(workspace, admitted.credential.secret, scope)
                company.require_read_identity(
                    probe.read_identity,
                    tuple(item.model for item in scope.models),
                    previous=plan.read_identity,
                )
                require_scoped_write_identity(
                    scope,
                    probe.write_identity,
                    admitted.credential.binding_hash,
                    target_hash=plan.read_identity.target_hash,
                    context_hash=plan.read_identity.context_hash,
                )
                if (
                    probe.write_identity.principal_hash
                    != probe.read_identity.principal_hash
                    or probe.lookup.target_hash != plan.read_identity.target_hash
                    or probe.lookup.scope_hash != scope.semantic_hash
                ):
                    raise MigrationConflictError(
                        "Company native lookup authority changed"
                    )
                updates = tuple(
                    row for row in plan.rows if row.disposition == "UPDATE"
                )
                identity_cache = resolve_company_child_crosswalk(
                    plan,
                    updates,
                    probe.lookup,
                )
                require_current_company_direct_memberships(
                    plan, updates, identity_cache, probe.reader,
                )
                membership_reader = probe.reader
                principal, permission, context_hash = (
                    probe.write_identity.principal_hash,
                    probe.write_identity.permission_hash,
                    probe.write_identity.context_hash,
                )
            claim = CompanyChildExecutionClaim(
                child.workspace_id,
                child.migration_run_id,
                CompanyGroupExecutionRequest.child_run_id(
                    operation_id, child.workspace_id
                ),
                plan.semantic_hash,
                plan.compiled_plan_hash,
                plan.root_hash,
                scope.semantic_hash,
                plan.mask_hash,
                plan.target_setup_hash,
                principal,
                permission,
                context_hash,
                content_hash(identity_cache),
                content_hash(
                    [
                        asdict(row)
                        for row in planned_company_attempts(plan, identity_cache)
                    ]
                ),
                plan.update_count,
            )
            children.append(
                PreparedCompanyChildExecution(
                    claim, plan, workspace, identity_cache, membership_reader
                )
            )
        request = CompanyGroupExecutionRequest(
            operation_id, approval, tuple(child.claim for child in children)
        )
        require_not_cancelled(cancellation)

        def reserve() -> CompanyGroupExecutionRequest:
            self._access.authorization.require(
                actor, Capability.EXPORT_PLAN_EXECUTE, project_id=project_id
            )
            self._admission.assert_current(admitted, actor=actor)
            return self._repository.reserve(draft, compilation, request, actor=actor)

        if original is not None:
            # Target IDs and write scope must remain exactly the originally
            # admitted ones even though expected values may have changed.
            def reopen_current() -> CompanyGroupExecutionRequest:
                self._access.authorization.require(
                    actor, Capability.EXPORT_PLAN_EXECUTE, project_id=project_id
                )
                self._admission.assert_current(admitted, actor=actor)
                if request != original:
                    raise MigrationConflictError(
                        "Company execution recovery authority changed"
                    )
                return self._repository.reopen(
                    draft,
                    compilation,
                    expected_approval_hash=approval.content_hash,
                    actor=actor,
                )

            current = self._run_local(reopen_current)
            if current != original:
                raise MigrationConflictError(
                    "Company execution recovery journal changed"
                )
            return PreparedCompanyGroupExecution(
                original, admitted, draft, compilation, tuple(children)
            )
        committed = self._run_local(reserve)
        return PreparedCompanyGroupExecution(
            committed, admitted, draft, compilation, tuple(children)
        )
