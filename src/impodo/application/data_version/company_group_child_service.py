"""Materialize actual group-owned DRAFT roots from exact checked context evidence."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, replace
from typing import Protocol

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
    CompanyContextMatchingSourceService,
)
from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationMatchingAdmission,
    CompanyDestinationMatchingAdmissionService,
)
from impodo.application.data_version.company_group_child_compilation import (
    CompanyGroupChildCompilationInputs,
    build_company_child_compilation_inputs,
    scoped_direct_membership_evidence,
)
from impodo.application.data_version.company_group_child_contracts import (
    CompanyChildContextProjection,
    CompanyGroupChildDraftReceipt,
    CompanyGroupChildDraftRequest,
    CompanyGroupChildReservation,
    CompanyGroupChildTargetContext,
)
from impodo.application.data_version.company_group_child_plan import (
    CompanyGroupCompiledDrafts,
    compile_company_group_child_drafts,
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
from impodo.application.data_version.company_group_draft_payload import (
    company_group_draft_header,
)
from impodo.application.data_version.company_group_draft_service import (
    CompanyGroupDraftService,
    CompanyGroupDraftView,
)
from impodo.application.data_version.company_group_execution_source import (
    prepare_company_group_execution_source,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyContextMatchEvidence,
)
from impodo.application.data_version.company_group_matching_service import (
    CompanyGroupMatchingResult,
    CompanyGroupMatchingService,
)
from impodo.application.data_version.company_group_operation_ownership import (
    CompanyGroupOperationOwnershipCandidate,
    build_company_group_operation_ownership,
)
from impodo.application.data_version.company_group_order_review import (
    build_company_group_order_candidate,
)
from impodo.application.data_version.company_group_preflight import (
    reconstruct_checked_draft,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewCandidate,
    CompanyGroupReviewChoice,
    build_company_group_review_candidate,
)
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    FaultInjector,
    MigrationConflictError,
    MigrationNotFoundError,
    require_uuid,
    utc_now,
)
from impodo.domain.run.models import MigrationRunPurpose
from impodo.domain.run.setup import MigrationRunTargetSetup
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.destination_identity_evidence import (
    protected_matching_origins_hash,
)
from impodo.domain.workspace.destination_matching import DestinationMatchPlan
from impodo.domain.workspace.models import MigrationWorkspace


class CompanyGroupChildRepository(Protocol):
    def existing_request(
        self,
        draft: CompanyGroupDraftRevision,
        operation_id: str,
        *,
        actor: Actor,
    ) -> CompanyGroupChildDraftRequest: ...

    def reserve(
        self,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupChildDraftRequest,
        *,
        actor: Actor,
    ) -> CompanyGroupChildReservation: ...

    def link_store(self, workspace: MigrationWorkspace, *, committed: bool) -> None: ...

    def commit(
        self,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupChildDraftRequest,
        *,
        actor: Actor,
    ) -> CompanyGroupChildDraftReceipt: ...

    def bind_target_setups(
        self,
        draft: CompanyGroupDraftRevision,
        receipt: CompanyGroupChildDraftReceipt,
        targets: tuple[CompanyGroupChildTargetContext, ...],
        *,
        actor: Actor,
    ) -> tuple[CompanyGroupChildTargetContext, ...]: ...


class CompanyGroupChildService:
    """Provision isolated foundation stores, never an ordinary source or plan."""

    def __init__(
        self,
        access: WorkspaceAccessService,
        admission: CompanyDestinationMatchingAdmissionService,
        drafts: CompanyGroupDraftService,
        repository: CompanyGroupChildRepository,
        publication: CompanyCompiledDraftPublication,
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self._access = access
        self._admission = admission
        self._drafts = drafts
        self._repository = repository
        self._publication = publication
        self._run_local = local_operation or direct_local_operation

    def prepare_checked_draft(
        self,
        source: CompanyContextMatchingSourceService,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        matching: CompanyGroupMatchingService,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        operation_id: str,
        purpose: MigrationRunPurpose = MigrationRunPurpose.TEST,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyCompiledDraftReceipt:
        """Prepare the current saved review, including exact durable retry.

        A committed receipt can be replayed without a native read. Uncommitted
        preparation must first reauthenticate and prove the original complete
        checked evidence; it never refreshes the stored review or authorizes a
        write. Explicit preflight and approval remain independent operations.
        """
        require_not_cancelled(cancellation)
        require_uuid(operation_id, "operation_id")
        if purpose is not MigrationRunPurpose.TEST:
            raise MigrationConflictError("Company transfer preparation supports test runs only")
        project_id = inputs.projection.receipt.acceptance.project_id
        self._authorize(actor, project_id)
        view, rows = self._drafts.load_review_rows(project_id, group_id, actor=actor)
        saved = view.revision.request
        _require_child_draft_source(view.revision, inputs)
        if (
            view.revision.revision != expected_draft_revision
            or saved.acceptance != inputs.projection.receipt.acceptance
            or saved.projection_hash != inputs.projection.receipt.content_hash
            or saved.mapping_hash != mapping.content_hash
        ):
            raise MigrationConflictError("The accepted company DRAFT changed; review again")

        def admit() -> CompanyDestinationMatchingAdmission:
            admitted = self._admission.admit(inputs, mapping, actor=actor)
            if saved.authority != CompanyGroupDraftAuthority.from_admission(
                admitted, odoo_major=mapping.destination_choice.selected.odoo_major
            ):
                raise MigrationConflictError("Company DRAFT destination authority changed")
            return admitted

        try:
            existing = self._publication.reopen(view.revision, actor=actor)
        except MigrationNotFoundError:
            existing = None
        if existing is not None:
            prior = existing.request.child_receipt.request
            if prior.operation_id != operation_id or prior.purpose != purpose:
                raise MigrationConflictError("Company compilation request changed")
            # Recheck current live authority after protected artifact authentication.
            self._run_local(admit)
            require_not_cancelled(cancellation)
            return existing

        checked = reconstruct_checked_draft(
            view, rows, inputs, mapping, matching, actor=actor, cancellation=cancellation
        )
        require_not_cancelled(cancellation)
        # A populated direct ownership observation is required before creating
        # any child roots for the qualified scoped subset.
        scoped_direct_membership_evidence(
            inputs, mapping, checked.ownership, checked.matches, cancellation=cancellation,
        )
        full_source = prepare_company_group_execution_source(
            source, inputs, actor=actor, cancellation=cancellation
        )
        require_not_cancelled(cancellation)
        # Reconstruction just proved this exact protected header and rows.
        # Use the same root request builder, but avoid a second DRAFT load,
        # reservation/commit and reopen of the child store inventory.
        request = _request_from_reconstructed_review(
            view, full_source, mapping, checked, checked.review, checked.ownership,
            operation_id, purpose,
        )
        admitted, reserved = self._run_local(
            lambda: self._reserve(view.revision, request, full_source, mapping, checked, actor)
        )
        prepared = self._compile_reserved(
            view.revision, full_source, mapping, checked, checked.review, checked.ownership,
            admitted, reserved, actor=actor, cancellation=cancellation,
        )
        compiled = CompanyGroupCompiledDrafts(
            prepared,
            compile_company_group_child_drafts(prepared, cancellation=cancellation),
        )
        return self._publication.publish(
            view.revision, admitted, compiled, actor=actor, cancellation=cancellation,
        )

    def provision_checked(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        checked: CompanyGroupMatchingResult,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        operation_id: str,
        purpose: MigrationRunPurpose,
        keep_choices: Sequence[CompanyGroupReviewChoice] = (),
        fault: FaultInjector | None = None,
    ) -> CompanyGroupChildDraftReceipt:
        """Rebuild exact committed DRAFT inputs, reserve roots and link stores.

        The persisted child's context descriptor names the accepted capture and
        match input inventory. No child data is copied and no setup/credential
        or execution review is established by this operation.
        """
        project_id = inputs.projection.receipt.acceptance.project_id
        self._authorize(actor, project_id)
        view = self._drafts.load(
            project_id,
            group_id,
            actor=actor,
            revision=expected_draft_revision,
        )
        _require_child_draft_source(view.revision, inputs)
        request = _build_request(
            view,
            inputs,
            mapping,
            checked,
            operation_id,
            purpose,
            keep_choices,
        )
        admitted, reserved = self._run_local(
            lambda: self._reserve(
                view.revision, request, inputs, mapping, checked, actor
            )
        )
        return self._complete(view.revision, request, admitted, reserved, actor, fault)

    def resume_from_draft(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        operation_id: str,
        fault: FaultInjector | None = None,
    ) -> CompanyGroupChildDraftReceipt:
        """Reopen an already reserved exact operation after process loss.

        The stored v7 protected header is authenticated and the accepted
        context inputs/mapping freshly reconstructed. No in-memory matching
        candidate, fresh Odoo match, or new provisioning intent is necessary.
        """
        project_id = inputs.projection.receipt.acceptance.project_id
        self._authorize(actor, project_id)
        view = self._drafts.load(
            project_id, group_id, actor=actor, revision=expected_draft_revision
        )
        request, admitted, reserved = self._reserve_checked_view(
            view, inputs, mapping, actor=actor, operation_id=operation_id
        )
        return self._complete(view.revision, request, admitted, reserved, actor, fault)

    def compile_drafts(
        self,
        source: CompanyContextMatchingSourceService,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        checked: CompanyGroupMatchingResult,
        review: CompanyGroupReviewCandidate,
        ownership: CompanyGroupOperationOwnershipCandidate,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        operation_id: str,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyGroupCompiledDrafts:
        """Compile the actual current child DRAFTs through the common row engine.

        Group-only preparation binds real target setup and reauthenticates
        the accepted source. Compiled plans remain protected transient drafts
        pending durable group publication, complete dependencies and preflight.
        """
        prepared = self.prepare_compilation(
            source,
            inputs,
            mapping,
            checked,
            review,
            ownership,
            actor=actor,
            group_id=group_id,
            expected_draft_revision=expected_draft_revision,
            operation_id=operation_id,
            cancellation=cancellation,
        )
        return CompanyGroupCompiledDrafts(
            prepared,
            compile_company_group_child_drafts(prepared, cancellation=cancellation),
        )

    def prepare_compilation(
        self,
        source: CompanyContextMatchingSourceService,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        checked: CompanyGroupMatchingResult,
        review: CompanyGroupReviewCandidate,
        ownership: CompanyGroupOperationOwnershipCandidate,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        operation_id: str,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyGroupChildCompilationInputs:
        """Prepare verified source rows/masks for an actual current child DRAFT.

        Reuse one authenticated source scan and the existing exact provisioning
        receipt. This may finish the original interrupted DRAFT provisioning
        operation, but never admits a target write, workspace approval or an
        ordinary execution snapshot.
        """
        return self._prepare_compilation_bound(
            source,
            inputs,
            mapping,
            checked,
            review,
            ownership,
            actor=actor,
            group_id=group_id,
            expected_draft_revision=expected_draft_revision,
            operation_id=operation_id,
            cancellation=cancellation,
        )[0]

    def publish_compiled_drafts(
        self,
        source: CompanyContextMatchingSourceService,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        checked: CompanyGroupMatchingResult,
        review: CompanyGroupReviewCandidate,
        ownership: CompanyGroupOperationOwnershipCandidate,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        operation_id: str,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyCompiledDraftReceipt:
        """Compile current exact DRAFT inputs and publish one protected group receipt."""
        prepared, draft, admitted = self._prepare_compilation_bound(
            source,
            inputs,
            mapping,
            checked,
            review,
            ownership,
            actor=actor,
            group_id=group_id,
            expected_draft_revision=expected_draft_revision,
            operation_id=operation_id,
            cancellation=cancellation,
        )
        compiled = CompanyGroupCompiledDrafts(
            prepared,
            compile_company_group_child_drafts(prepared, cancellation=cancellation),
        )
        return self._publication.publish(
            draft,
            admitted,
            compiled,
            actor=actor,
            cancellation=cancellation,
        )

    def reopen_compiled_drafts(
        self,
        project_id: str,
        group_id: str,
        *,
        actor: Actor,
        expected_draft_revision: int,
    ) -> CompanyCompiledDraftReceipt:
        """Reauthenticate durable plans; no write, approval, or ordinary run admission."""
        view = self._drafts.load(
            project_id, group_id, actor=actor, revision=expected_draft_revision
        )
        return self._publication.reopen(view.revision, actor=actor)

    def _prepare_compilation_bound(
        self,
        source: CompanyContextMatchingSourceService,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        checked: CompanyGroupMatchingResult,
        review: CompanyGroupReviewCandidate,
        ownership: CompanyGroupOperationOwnershipCandidate,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        operation_id: str,
        cancellation: CancellationProbe | None,
    ) -> tuple[
        CompanyGroupChildCompilationInputs,
        CompanyGroupDraftRevision,
        CompanyDestinationMatchingAdmission,
    ]:
        require_not_cancelled(cancellation)
        self._authorize(actor, inputs.projection.receipt.acceptance.project_id)
        view = self._drafts.load(
            inputs.projection.receipt.acceptance.project_id,
            group_id,
            actor=actor,
            revision=expected_draft_revision,
        )
        _require_child_draft_source(view.revision, inputs)
        full_source = prepare_company_group_execution_source(
            source, inputs, actor=actor, cancellation=cancellation
        )
        require_not_cancelled(cancellation)
        _, admitted, reserved = self._reserve_checked_view(
            view, full_source, mapping, actor=actor, operation_id=operation_id
        )
        return self._compile_reserved(
            view.revision, full_source, mapping, checked, review, ownership,
            admitted, reserved, actor=actor, cancellation=cancellation,
        ), view.revision, admitted

    def _compile_reserved(
        self,
        draft: CompanyGroupDraftRevision,
        full_source: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        checked: CompanyGroupMatchingResult,
        review: CompanyGroupReviewCandidate,
        ownership: CompanyGroupOperationOwnershipCandidate,
        admitted: CompanyDestinationMatchingAdmission,
        reserved: CompanyGroupChildReservation,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None,
    ) -> CompanyGroupChildCompilationInputs:
        """Authenticate source rows and link/commit the same exact reserved children."""
        receipt = reserved.receipt
        compilation = build_company_child_compilation_inputs(
            full_source,
            mapping,
            checked.candidate,
            review,
            ownership,
            checked.matches,
            draft,
            receipt,
            cancellation=cancellation,
        )
        require_not_cancelled(cancellation)
        self._link_stores(reserved, fault=None)
        require_not_cancelled(cancellation)
        targets = self._run_local(
            lambda: self._bind_compilation_targets(draft, receipt, admitted, mapping, actor)
        )
        return replace(compilation, target_contexts=targets)

    def _bind_compilation_targets(
        self,
        draft: CompanyGroupDraftRevision,
        receipt: CompanyGroupChildDraftReceipt,
        admitted: CompanyDestinationMatchingAdmission,
        mapping: CompanyProjectionMapping,
        actor: Actor,
    ) -> tuple[CompanyGroupChildTargetContext, ...]:
        self._authorize(actor, receipt.request.project_id)
        self._admission.assert_current(admitted, actor=actor)
        workspace = admitted.workspace
        mode = workspace.destination_odoo_connection_mode
        if mode is None or admitted.mapping_hash != mapping.content_hash:
            raise MigrationConflictError("Company child destination setup changed")
        now = utc_now()
        targets = tuple(
            CompanyGroupChildTargetContext(
                child,
                MigrationRunTargetSetup(
                    child.migration_run_id,
                    receipt.request.project_id,
                    1,
                    mode,
                    workspace.destination_odoo_base_url,
                    workspace.destination_odoo_database,
                    workspace.intended_applications,
                    now,
                    mapped.destination_company.binding_hash,
                    child.workspace_id,
                ),
                mapped.destination_company,
            )
            for child, mapped in zip(receipt.children, mapping.contexts, strict=True)
        )
        return self._repository.bind_target_setups(draft, receipt, targets, actor=actor)

    def _reserve_checked_view(
        self,
        view: CompanyGroupDraftView,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        operation_id: str,
    ) -> tuple[
        CompanyGroupChildDraftRequest,
        CompanyDestinationMatchingAdmission,
        CompanyGroupChildReservation,
    ]:
        """Reuse one authenticated draft view for exact provisioning recovery."""

        _require_child_draft_source(view.revision, inputs)

        def reserve_existing():
            request = self._repository.existing_request(
                view.revision,
                operation_id,
                actor=actor,
            )
            _require_resumed_contexts(view, inputs, mapping, request)
            admitted, reserved = self._reserve(
                view.revision,
                request,
                inputs,
                mapping,
                None,
                actor,
            )
            return request, admitted, reserved

        # Request and current-authority admission have independent completed
        # transactions inside one local phase. No artifact or Odoo read here.
        return self._run_local(reserve_existing)

    def _complete(
        self,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupChildDraftRequest,
        admitted: CompanyDestinationMatchingAdmission,
        reserved: CompanyGroupChildReservation,
        actor: Actor,
        fault: FaultInjector | None,
    ) -> CompanyGroupChildDraftReceipt:
        self._link_stores(reserved, fault=fault)
        return self._run_local(lambda: self._commit(draft, request, admitted, actor))

    def _link_stores(
        self, reserved: CompanyGroupChildReservation, *, fault: FaultInjector | None
    ) -> None:
        if fault is not None:
            fault("GROUP_CHILD_ROOTS_RESERVED")
        # No retained registry/store owner survives either local unit of work.
        for workspace in reserved.workspaces:
            self._repository.link_store(workspace, committed=reserved.committed)
            if fault is not None:
                fault("GROUP_CHILD_STORE_LINKED")

    def _reserve(
        self,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupChildDraftRequest,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        checked: CompanyGroupMatchingResult | None,
        actor: Actor,
    ) -> tuple[CompanyDestinationMatchingAdmission, CompanyGroupChildReservation]:
        self._authorize(actor, request.project_id)
        admitted = self._admission.admit(inputs, mapping, actor=actor)
        if checked is not None:
            CompanyGroupDraftService._require_checked_authority(
                admitted, mapping, checked
            )
        current = CompanyGroupDraftAuthority.from_admission(
            admitted, odoo_major=mapping.destination_choice.selected.odoo_major
        )
        if draft.request.authority != current:
            raise MigrationConflictError(
                "Company group destination authority changed; review again"
            )
        return admitted, self._repository.reserve(draft, request, actor=actor)

    def _commit(
        self,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupChildDraftRequest,
        admitted: CompanyDestinationMatchingAdmission,
        actor: Actor,
    ) -> CompanyGroupChildDraftReceipt:
        self._authorize(actor, request.project_id)
        self._admission.assert_current(admitted, actor=actor)
        return self._repository.commit(draft, request, actor=actor)

    def _authorize(self, actor: Actor, project_id: str) -> None:
        for capability in (
            Capability.PROJECT_VIEW,
            Capability.PROJECT_EDIT,
            Capability.PROTECTED_EVIDENCE_READ,
            Capability.PROTECTED_EVIDENCE_MANAGE,
            Capability.MIGRATION_RUN_CREATE,
            Capability.MIGRATION_WORKSPACE_CREATE,
        ):
            self._access.authorization.require(actor, capability, project_id=project_id)


def _require_child_draft_source(draft: CompanyGroupDraftRevision, inputs: CompanyContextMatchingInputs) -> None:
    """Child preparation has only the exact admitted live or receiving archive owner."""
    if (
        draft.request.acceptance != inputs.projection.receipt.acceptance
        or draft.request.source_archive_coordinator != inputs.archive_coordinator
        or draft.request.owner.source_workspace_id != inputs.source_workspace_id
    ):
        raise MigrationConflictError("Company child preparation source authority changed")

def _build_request(
    view: CompanyGroupDraftView,
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    checked: CompanyGroupMatchingResult,
    operation_id: str,
    purpose: MigrationRunPurpose,
    keeps: Sequence[CompanyGroupReviewChoice],
) -> CompanyGroupChildDraftRequest:
    """Refuse caller-carried or stale draft projections and review ownership."""
    saved = view.revision.request
    if (
        saved.acceptance != inputs.projection.receipt.acceptance
        or saved.projection_hash != inputs.projection.receipt.content_hash
        or saved.mapping_hash != mapping.content_hash
    ):
        raise MigrationConflictError("The accepted company source or mapping changed")
    order = build_company_group_order_candidate(
        inputs, mapping, checked.candidate, checked.matches
    )
    review = build_company_group_review_candidate(
        checked.candidate, checked.matches, order, choices=keeps
    )
    ownership = build_company_group_operation_ownership(
        inputs, mapping, checked.candidate, review, checked.matches
    )
    if order != checked.order:
        raise MigrationConflictError("The checked company group DRAFT order changed")
    return _request_from_reconstructed_review(
        view, inputs, mapping, checked, review, ownership, operation_id, purpose,
    )


def _request_from_reconstructed_review(
    view: CompanyGroupDraftView,
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    checked: CompanyGroupMatchingResult,
    review: CompanyGroupReviewCandidate,
    ownership: CompanyGroupOperationOwnershipCandidate,
    operation_id: str,
    purpose: MigrationRunPurpose,
) -> CompanyGroupChildDraftRequest:
    """Build child context bindings from already proved exact planning evidence."""
    saved = view.revision.request
    if (
        saved.acceptance != inputs.projection.receipt.acceptance
        or saved.projection_hash != inputs.projection.receipt.content_hash
        or saved.mapping_hash != mapping.content_hash
        or saved.order_hash != content_hash(asdict(review.order))
        or saved.review_hash != review.content_hash
        or saved.ownership_hash != ownership.content_hash
        or saved.context_plan_hashes != review.context_plan_hashes
        or saved.totals != review.totals
        or canonical_json(view.manifest.header)
        != canonical_json(
            company_group_draft_header(saved, mapping, checked, review, ownership)
        )
    ):
        raise MigrationConflictError(
            "The checked company group DRAFT changed; review and save again"
        )
    contexts = tuple(
        _context_projection(
            inputs, mapped.source.context_hash, mapped.destination_context_hash, match
        )
        for mapped, match in zip(mapping.contexts, checked.matches, strict=True)
    )
    return CompanyGroupChildDraftRequest(
        saved.owner.group_id,
        saved.owner.project_id,
        saved.owner.data_version_id,
        view.revision.revision,
        view.revision.content_hash,
        operation_id,
        purpose,
        contexts,
    )


def _context_projection(
    inputs: CompanyContextMatchingInputs,
    source_context_hash: str,
    destination_context_hash: str,
    match: CompanyContextMatchEvidence,
) -> CompanyChildContextProjection:
    if match.source_context_hash != source_context_hash:
        raise MigrationConflictError("Company child context projection changed")
    return _projection_from_plan(
        inputs,
        source_context_hash,
        destination_context_hash,
        match.plan,
        match.evidence.source_origins_hash,
        match.evidence.relationship_scope_hash,
    )


def _projection_from_plan(
    inputs: CompanyContextMatchingInputs,
    source_context_hash: str,
    destination_context_hash: str,
    plan: DestinationMatchPlan,
    origins_hash: str,
    relationship_hash: str | None,
) -> CompanyChildContextProjection:
    source = inputs.context_for(source_context_hash)
    scope_hash = source.relationship_scope.content_hash
    if (
        plan.source_selection_hash != source.selection.content_hash
        or plan.source_schema_hash != source.schema.content_hash
        or relationship_hash != scope_hash
        or plan.destination_read_context_hash != destination_context_hash
    ):
        raise MigrationConflictError("Company child context projection changed")
    datasets = tuple(
        (
            item.dataset_id,
            item.plan_hash,
            item.snapshot_hash,
            dict(item.context_row_counts)[source_context_hash],
        )
        for item in inputs.projection.receipt.models
    )
    if {item[0] for item in datasets} != {
        item.dataset_id for item in source.selection.datasets
    }:
        raise MigrationConflictError("Company child context dataset inventory changed")
    return CompanyChildContextProjection(
        source_context_hash,
        destination_context_hash,
        source.selection.content_hash,
        source.schema.content_hash,
        origins_hash,
        scope_hash,
        plan.content_hash,
        datasets,
    )


def _require_resumed_contexts(
    view: CompanyGroupDraftView,
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    request: CompanyGroupChildDraftRequest,
) -> None:
    saved = view.revision.request
    if (
        saved.acceptance != inputs.projection.receipt.acceptance
        or saved.projection_hash != inputs.projection.receipt.content_hash
        or saved.mapping_hash != mapping.content_hash
    ):
        raise MigrationConflictError("The accepted company source or mapping changed")
    header = view.manifest.header
    try:
        if canonical_json(header["destination_choice"]) != canonical_json(
            asdict(mapping.destination_choice)
        ):
            raise ValueError("destination choice")
        raw = header["contexts"]
        if not isinstance(raw, (list, tuple)):
            raise TypeError("contexts")
        for mapped, child, context in zip(
            mapping.contexts, request.contexts, raw, strict=True
        ):
            if not isinstance(context, dict):
                raise TypeError("context")
            source_hash = mapped.source.context_hash
            source = inputs.context_for(source_hash)
            plan = DestinationMatchPlan.from_json(canonical_json(context["plan"]))
            origins_hash = protected_matching_origins_hash(source.source_origins)
            if (
                context["source_context_hash"] != source_hash
                or context["plan_hash"] != plan.content_hash
                or context["source_origins_hash"] != origins_hash
                or plan.workspace_id != saved.owner.destination_workspace_id
                or plan.destination_target_hash
                != saved.authority.destination_target_hash
                or plan.destination_credential_binding_hash
                != saved.authority.destination_credential_binding_hash
                or plan.destination_read_principal_hash
                != saved.authority.destination_read_principal_hash
                or child
                != _projection_from_plan(
                    inputs,
                    source_hash,
                    mapped.destination_context_hash,
                    plan,
                    origins_hash,
                    context["relationship_scope_hash"],
                )
            ):
                raise ValueError("context")
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise MigrationConflictError(
            "The stored company child context changed; review the current DRAFT"
        ) from error
