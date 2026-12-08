"""Record a checked group and explicit consolidated approval without admitting writes."""

from __future__ import annotations

from dataclasses import dataclass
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
    CompanyGroupPreflightReceipt,
    CompanyGroupPreflightRequest,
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
)
from impodo.application.data_version.company_group_preflight import (
    CompanyGroupDraftPreflight,
    CompanyGroupPreflightService,
)
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationOperationState,
    require_revision,
)
from impodo.domain.shared.access import Actor, AuthorizationError, Capability


@dataclass(frozen=True, slots=True)
class CompanyGroupReviewStatus:
    """Current value-free ledger presentation, never execution admission."""

    compilation: CompanyCompiledDraftReceipt | None = None
    preflight: CompanyGroupPreflightReceipt | None = None
    preflight_status: MigrationOperationState | None = None
    approval: CompanyGroupApprovalReceipt | None = None
    can_approve: bool = False


class CompanyGroupApprovalRepository(Protocol):
    def current_review(
        self,
        draft: CompanyGroupDraftRevision,
        *,
        actor: Actor,
        include_approval: bool,
    ) -> CompanyGroupReviewStatus: ...

    def reserve(
        self, draft: CompanyGroupDraftRevision, *, operation_id: str, actor: Actor
    ) -> tuple[CompanyGroupPreflightRequest, CompanyGroupPreflightReceipt | None]: ...
    def commit(
        self,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupPreflightRequest,
        report: CompanyGroupDraftPreflight,
        *,
        actor: Actor,
    ) -> CompanyGroupPreflightReceipt: ...
    def fail(self, request: CompanyGroupPreflightRequest, *, actor: Actor) -> None: ...
    def reopen_preflight(
        self,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
        *,
        preflight_operation_id: str,
        expected_preflight_hash: str,
        actor: Actor,
    ) -> CompanyGroupPreflightReceipt: ...
    def approval(
        self,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt | None,
        *,
        preflight_operation_id: str,
        expected_preflight_hash: str,
        actor: Actor,
        allow_create: bool,
    ) -> CompanyGroupApprovalReceipt: ...


class CompanyGroupApprovalService:
    """Issue evidence only through the shared checker and existing actor capabilities.

    Neither a report nor an approval is accepted from an untrusted caller.
    Future execution must still authenticate the protected rows, recheck native
    drift and current local authority, and admit a separately journaled load.
    """

    def __init__(
        self,
        access: WorkspaceAccessService,
        admission: CompanyDestinationMatchingAdmissionService,
        drafts: CompanyGroupDraftService,
        compiled: CompanyCompiledDraftPublication,
        preflight: CompanyGroupPreflightService,
        repository: CompanyGroupApprovalRepository,
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self._access = access
        self._admission = admission
        self._drafts = drafts
        self._compiled = compiled
        self._preflight = preflight
        self._repository = repository
        self._run_local = local_operation or direct_local_operation

    def current_review(
        self,
        project_id: str,
        group_id: str,
        *,
        actor: Actor,
        expected_draft_revision: int,
    ) -> CompanyGroupReviewStatus:
        """Display committed control evidence without a source scan or Odoo reads.

        The browser must also reopen its exact current company mapping and
        verify its source/credential authority before offering actions. Every
        action independently admits the actual source and destination again.
        """
        require_revision(expected_draft_revision)

        def read() -> CompanyGroupReviewStatus:
            self._access.authorization.require(
                actor, Capability.PREFLIGHT_RUN, project_id=project_id
            )
            draft = self._drafts.load_revision(project_id, group_id, actor=actor)
            if draft.revision != expected_draft_revision:
                raise MigrationConflictError("Company group review changed; reload")
            try:
                self._access.authorization.require(
                    actor, Capability.EXPORT_PLAN_APPROVE, project_id=project_id
                )
            except AuthorizationError:
                include_approval = False
            else:
                include_approval = True
            return self._repository.current_review(
                draft, actor=actor, include_approval=include_approval
            )

        return self._run_local(read)

    def check_and_record(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        operation_id: str,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyGroupPreflightReceipt:
        """Perform one real read-only check; exact committed replay does not reread Odoo."""
        require_not_cancelled(cancellation)

        def reserve() -> tuple[
            CompanyGroupDraftRevision,
            CompanyDestinationMatchingAdmission,
            tuple[CompanyGroupPreflightRequest, CompanyGroupPreflightReceipt | None],
        ]:
            # Group the owner, destination and reservation reads within one
            # bounded local phase. The shared checker authenticates the full
            # manifest/pages outside that phase before any destination read.
            draft = self._load_draft(
                inputs,
                mapping,
                actor,
                group_id,
                expected_draft_revision,
                Capability.PREFLIGHT_RUN,
                control_only=True,
            )
            admitted = self._admit_current(draft, inputs, mapping, actor)
            return (
                draft,
                admitted,
                self._repository.reserve(draft, operation_id=operation_id, actor=actor),
            )

        draft, admitted, (request, previous) = self._run_local(reserve)
        if previous is not None:
            if (
                self._load_draft(
                    inputs,
                    mapping,
                    actor,
                    group_id,
                    expected_draft_revision,
                    Capability.PREFLIGHT_RUN,
                )
                != draft
            ):
                raise MigrationConflictError("Company preflight DRAFT changed")
            compilation = self._compiled.reopen(draft, actor=actor)
            request.require_draft(draft, compilation)
            # Another check may have superseded the receipt during immutable
            # artifact authentication. Never return a stale check as current.
            return self._run_local(
                lambda: self._reopen(
                    draft,
                    admitted,
                    compilation,
                    request.operation_id,
                    previous.content_hash,
                    actor,
                )
            )
        try:
            report = self._preflight.check(
                inputs,
                mapping,
                actor=actor,
                group_id=group_id,
                expected_draft_revision=expected_draft_revision,
                cancellation=cancellation,
            )
            require_not_cancelled(cancellation)
            return self._run_local(
                lambda: self._commit(draft, admitted, request, report, actor)
            )
        except BaseException as error:
            try:
                self._run_local(lambda: self._repository.fail(request, actor=actor))
            except Exception:  # noqa: BLE001 - preserve the original check failure
                error.add_note(
                    "Interrupted company preflight could not be recorded; check again"
                )
            raise

    def reopen_preflight(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        preflight_operation_id: str,
        expected_preflight_hash: str,
    ) -> CompanyGroupPreflightReceipt:
        """Reopen an exact current check without contacting either Odoo database."""
        draft, admitted, compilation = self._prepare_local(
            inputs,
            mapping,
            actor,
            group_id,
            expected_draft_revision,
            Capability.PREFLIGHT_RUN,
        )
        return self._run_local(
            lambda: self._reopen(
                draft,
                admitted,
                compilation,
                preflight_operation_id,
                expected_preflight_hash,
                actor,
            )
        )

    def approve(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        preflight_operation_id: str,
        expected_preflight_hash: str,
    ) -> CompanyGroupApprovalReceipt:
        """Explicitly approve only the exact current, fresh and qualified check."""
        return self._approval(
            inputs,
            mapping,
            actor,
            group_id,
            expected_draft_revision,
            preflight_operation_id,
            expected_preflight_hash,
            allow_create=True,
        )

    def reopen_approval(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        preflight_operation_id: str,
        expected_preflight_hash: str,
    ) -> CompanyGroupApprovalReceipt:
        """Reopen still-current consent, not an ordinary or native write grant."""
        return self._approval(
            inputs,
            mapping,
            actor,
            group_id,
            expected_draft_revision,
            preflight_operation_id,
            expected_preflight_hash,
            allow_create=False,
        )

    def reopen_approval_for_preflight(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        preflight_operation_id: str,
        expected_preflight_hash: str,
    ) -> CompanyGroupApprovalReceipt:
        """Reopen exact consent just before a fresh full protected preflight.

        This control-only read is not sufficient to execute. The fresh
        preflight immediately authenticates the complete protected manifest
        and plans before Odoo reads; execution then independently fences the
        same current draft, consent, credential and journal reservation.
        """
        def read() -> CompanyGroupApprovalReceipt:
            draft = self._load_draft(
                inputs, mapping, actor, group_id, expected_draft_revision,
                Capability.EXPORT_PLAN_APPROVE, control_only=True,
            )
            self._admit_current(draft, inputs, mapping, actor)
            return self._repository.approval(
                draft, None,
                preflight_operation_id=preflight_operation_id,
                expected_preflight_hash=expected_preflight_hash,
                actor=actor, allow_create=False,
            )

        return self._run_local(read)

    def _load_draft(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        actor: Actor,
        group_id: str,
        revision: int,
        capability: Capability,
        *,
        control_only: bool = False,
    ) -> CompanyGroupDraftRevision:
        source = inputs.projection.receipt.acceptance
        self._access.authorization.require(
            actor, capability, project_id=source.project_id
        )
        if control_only:
            draft = self._drafts.load_revision(
                source.project_id, group_id, actor=actor, revision=revision
            )
        else:
            draft = self._drafts.load(
                source.project_id, group_id, actor=actor, revision=revision
            ).revision
        if (
            draft.request.acceptance != source
            or draft.request.source_archive_coordinator != inputs.archive_coordinator
            or draft.request.projection_hash != inputs.projection.receipt.content_hash
            or draft.request.mapping_hash != mapping.content_hash
        ):
            raise MigrationConflictError(
                "Company group source or mapping changed; review again"
            )
        return draft

    def _admit_current(
        self,
        draft: CompanyGroupDraftRevision,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        actor: Actor,
    ) -> CompanyDestinationMatchingAdmission:
        admitted = self._admission.admit(inputs, mapping, actor=actor)
        if draft.request.authority != CompanyGroupDraftAuthority.from_admission(
            admitted, odoo_major=mapping.destination_choice.selected.odoo_major
        ):
            raise MigrationConflictError(
                "Company group destination authority changed; review again"
            )
        return admitted

    def _commit(
        self,
        draft: CompanyGroupDraftRevision,
        admitted: CompanyDestinationMatchingAdmission,
        request: CompanyGroupPreflightRequest,
        report: CompanyGroupDraftPreflight,
        actor: Actor,
    ) -> CompanyGroupPreflightReceipt:
        self._access.authorization.require(
            actor, Capability.PREFLIGHT_RUN, project_id=request.owner.project_id
        )
        self._admission.assert_current(admitted, actor=actor)
        return self._repository.commit(draft, request, report, actor=actor)

    def _prepare_local(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        actor: Actor,
        group_id: str,
        revision: int,
        capability: Capability,
    ) -> tuple[
        CompanyGroupDraftRevision,
        CompanyDestinationMatchingAdmission,
        CompanyCompiledDraftReceipt,
    ]:
        draft = self._load_draft(inputs, mapping, actor, group_id, revision, capability)
        admitted = self._admit_current(draft, inputs, mapping, actor)
        # The bounded artifact read is outside the retained local DB phase.
        compilation = self._compiled.reopen(draft, actor=actor)
        return draft, admitted, compilation

    def _reopen(
        self,
        draft: CompanyGroupDraftRevision,
        admitted: CompanyDestinationMatchingAdmission,
        compilation: CompanyCompiledDraftReceipt,
        preflight_operation_id: str,
        expected_preflight_hash: str,
        actor: Actor,
    ) -> CompanyGroupPreflightReceipt:
        self._admission.assert_current(admitted, actor=actor)
        return self._repository.reopen_preflight(
            draft,
            compilation,
            preflight_operation_id=preflight_operation_id,
            expected_preflight_hash=expected_preflight_hash,
            actor=actor,
        )

    def _approval(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        actor: Actor,
        group_id: str,
        revision: int,
        preflight_operation_id: str,
        expected_preflight_hash: str,
        *,
        allow_create: bool,
    ) -> CompanyGroupApprovalReceipt:
        draft, admitted, compilation = self._prepare_local(
            inputs,
            mapping,
            actor,
            group_id,
            revision,
            Capability.EXPORT_PLAN_APPROVE,
        )

        def finish() -> CompanyGroupApprovalReceipt:
            self._access.authorization.require(
                actor,
                Capability.EXPORT_PLAN_APPROVE,
                project_id=draft.request.owner.project_id,
            )
            self._admission.assert_current(admitted, actor=actor)
            return self._repository.approval(
                draft,
                compilation,
                preflight_operation_id=preflight_operation_id,
                expected_preflight_hash=expected_preflight_hash,
                actor=actor,
                allow_create=allow_create,
            )

        return self._run_local(finish)
