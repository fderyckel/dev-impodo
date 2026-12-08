"""Publish and reopen group-only child DRAFT plans, never ordinary execution."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Protocol

from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationMatchingAdmission,
    CompanyDestinationMatchingAdmissionService,
)
from impodo.application.data_version.company_group_child_plan import (
    CompanyGroupCompiledDrafts,
)
from impodo.application.data_version.company_group_compiled_contracts import (
    CompanyCompiledDraftReceipt,
    CompanyCompiledDraftRequest,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
)
from impodo.domain.shared.access import Actor, Capability


class CompiledDraftRepository(Protocol):
    def get(
        self, draft: CompanyGroupDraftRevision, *, actor: Actor
    ) -> CompanyCompiledDraftReceipt | None: ...
    def commit(
        self,
        draft: CompanyGroupDraftRevision,
        receipt: CompanyCompiledDraftReceipt,
        *,
        actor: Actor,
    ) -> CompanyCompiledDraftReceipt: ...
    def staging_is_referenced(
        self, staged: CompanyCompiledDraftReceipt, *, actor: Actor
    ) -> bool: ...


class CompiledDraftStore(Protocol):
    def stage(
        self,
        request: CompanyCompiledDraftRequest,
        compiled: CompanyGroupCompiledDrafts,
        *,
        odoo_major: int,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyCompiledDraftReceipt: ...
    def read(
        self, receipt: CompanyCompiledDraftReceipt
    ) -> Iterator[dict[str, object]]: ...
    def discard_unpublished(self, receipt: CompanyCompiledDraftReceipt) -> None: ...


class CompanyCompiledDraftPublication:
    """An application-internal publication reached only after the shared compiler."""

    def __init__(
        self,
        access: WorkspaceAccessService,
        admission: CompanyDestinationMatchingAdmissionService,
        repository: CompiledDraftRepository,
        evidence: CompiledDraftStore,
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self._access = access
        self._admission = admission
        self._repository = repository
        self._evidence = evidence
        self._run_local = local_operation or direct_local_operation

    def publish(
        self,
        draft: CompanyGroupDraftRevision,
        admitted: CompanyDestinationMatchingAdmission,
        compiled: CompanyGroupCompiledDrafts,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyCompiledDraftReceipt:
        require_not_cancelled(cancellation)
        request = CompanyCompiledDraftRequest.from_compilation(compiled)
        request.require_draft(draft)
        existing = self._run_local(lambda: self._get_current(draft, admitted, actor))
        if existing is not None:
            if existing.request != request:
                raise MigrationConflictError(
                    "Company compiled DRAFT changed; review a new revision"
                )
            self._authenticate(existing, cancellation)
            return existing
        staged = self._evidence.stage(
            request,
            compiled,
            odoo_major=draft.request.authority.odoo_major,
            cancellation=cancellation,
        )
        try:
            require_not_cancelled(cancellation)
            committed = self._run_local(
                lambda: self._commit(draft, admitted, staged, actor)
            )
        except BaseException as error:
            self._discard_if_unpublished(staged, actor, error)
            raise
        if committed != staged:
            self._discard_if_unpublished(staged, actor, None)
        self._authenticate(committed, cancellation)
        return committed

    def _get_current(
        self,
        draft: CompanyGroupDraftRevision,
        admitted: CompanyDestinationMatchingAdmission,
        actor: Actor,
    ) -> CompanyCompiledDraftReceipt | None:
        receipt = self._repository.get(draft, actor=actor)
        if receipt is not None:
            self._admission.assert_current(admitted, actor=actor)
        return receipt

    def _commit(
        self,
        draft: CompanyGroupDraftRevision,
        admitted: CompanyDestinationMatchingAdmission,
        staged: CompanyCompiledDraftReceipt,
        actor: Actor,
    ) -> CompanyCompiledDraftReceipt:
        self._access.authorization.require(
            actor,
            Capability.PROTECTED_EVIDENCE_MANAGE,
            project_id=draft.request.owner.project_id,
        )
        self._admission.assert_current(admitted, actor=actor)
        return self._repository.commit(draft, staged, actor=actor)

    def reopen(
        self,
        draft: CompanyGroupDraftRevision,
        *,
        actor: Actor,
        consume_plan: Callable[[dict[str, object]], None] | None = None,
    ) -> CompanyCompiledDraftReceipt:
        """Authenticate one current group revision without any native calls or credentials."""
        project_id = draft.request.owner.project_id
        self._access.authorization.require(
            actor, Capability.PROJECT_VIEW, project_id=project_id
        )
        self._access.authorization.require(
            actor, Capability.PROTECTED_EVIDENCE_READ, project_id=project_id
        )
        receipt = self._run_local(lambda: self._repository.get(draft, actor=actor))
        if receipt is None:
            raise MigrationNotFoundError("Company compiled DRAFT not found")
        self._authenticate(receipt, None, consume_plan=consume_plan)
        return receipt

    def _authenticate(
        self,
        receipt: CompanyCompiledDraftReceipt,
        cancellation: CancellationProbe | None,
        *,
        consume_plan: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        for plan in self._evidence.read(receipt):
            require_not_cancelled(cancellation)
            if consume_plan is not None:
                consume_plan(plan)

    def _discard_if_unpublished(
        self,
        staged: CompanyCompiledDraftReceipt,
        actor: Actor,
        error: BaseException | None,
    ) -> None:
        try:
            if not self._run_local(
                lambda: self._repository.staging_is_referenced(staged, actor=actor)
            ):
                self._evidence.discard_unpublished(staged)
        except Exception as cleanup_error:
            if error is not None:
                error.add_note(
                    "Unpublished compiled company DRAFT could not be safely discarded"
                )
            else:
                raise MigrationConflictError(
                    "Compiled company DRAFT saved; unpublished staging could not be safely discarded"
                ) from cleanup_error
