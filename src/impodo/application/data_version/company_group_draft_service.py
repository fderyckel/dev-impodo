"""Publish and reopen exact protected DRAFT groups, never child approvals."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Protocol

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationMatchingAdmission,
    CompanyDestinationMatchingAdmissionService,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftArtifactReference,
    CompanyGroupDraftAuthority,
    CompanyGroupDraftManifest,
    CompanyGroupDraftOwner,
    CompanyGroupDraftRequest,
    CompanyGroupDraftRevision,
    CompanyGroupDraftStagedEvidence,
)
from impodo.application.data_version.company_group_draft_payload import (
    company_group_draft_header,
    company_group_draft_rows,
)
from impodo.application.data_version.company_group_matching_service import (
    CompanyGroupMatchingResult,
)
from impodo.application.data_version.company_group_operation_ownership import (
    CompanyGroupOperationOwnershipCandidate,
    build_company_group_operation_ownership,
)
from impodo.application.data_version.company_group_order_review import (
    build_company_group_order_candidate,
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
from impodo.application.workspace.access import (
    WorkspaceAccessService,
    bind_workspace_access_context,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.project.foundation import MigrationConflictError, require_uuid
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Actor, Capability


class CompanyGroupDraftRepository(Protocol):
    """Registry CAS and exact committed DRAFT receipt operations."""

    def reserve(
        self,
        request: CompanyGroupDraftRequest,
        *,
        actor: Actor,
    ) -> CompanyGroupDraftRevision | None: ...

    def commit(
        self,
        request: CompanyGroupDraftRequest,
        manifest: CompanyGroupDraftArtifactReference,
        *,
        actor: Actor,
    ) -> CompanyGroupDraftRevision: ...

    def get(
        self,
        project_id: str,
        group_id: str,
        *,
        revision: int | None = None,
    ) -> CompanyGroupDraftRevision: ...

    def manifest_is_referenced(
        self, request: CompanyGroupDraftRequest, artifact_id: str
    ) -> bool: ...


class CompanyGroupDraftEvidenceStore(Protocol):
    """Authenticated protected draft pages, separate from registry transactions."""

    def stage(
        self,
        request: CompanyGroupDraftRequest,
        header: Mapping[str, object],
        rows: Iterable[dict[str, object]],
    ) -> CompanyGroupDraftStagedEvidence: ...

    def discard_unpublished(
        self, project_id: str, staged: CompanyGroupDraftStagedEvidence
    ) -> None: ...

    def read_manifest(
        self, revision: CompanyGroupDraftRevision
    ) -> CompanyGroupDraftManifest: ...

    def read_page(
        self,
        revision: CompanyGroupDraftRevision,
        manifest: CompanyGroupDraftManifest,
        page_number: int,
    ) -> tuple[dict[str, object], ...]: ...


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupDraftView:
    """Protected historical presentation evidence, not a current write decision."""

    revision: CompanyGroupDraftRevision
    manifest: CompanyGroupDraftManifest


@dataclass(frozen=True, slots=True, repr=False)
class _DraftReservation:
    admission: CompanyDestinationMatchingAdmission
    request: CompanyGroupDraftRequest
    replay: CompanyGroupDraftRevision | None


class CompanyGroupDraftService:
    """Save one checked group and explicit keep choices with fresh local authority."""

    def __init__(
        self,
        access: WorkspaceAccessService,
        admission: CompanyDestinationMatchingAdmissionService,
        repository: CompanyGroupDraftRepository,
        evidence: CompanyGroupDraftEvidenceStore,
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self._access = access
        self._admission = admission
        self._repository = repository
        self._evidence = evidence
        self._run_local = local_operation or direct_local_operation

    def save_checked(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        checked: CompanyGroupMatchingResult,
        *,
        actor: Actor,
        group_id: str,
        operation_id: str,
        expected_revision: int | None,
        keep_choices: Sequence[CompanyGroupReviewChoice] = (),
    ) -> CompanyGroupDraftView:
        """Persist a server-side checked candidate, not caller-provided serialized evidence.

        The draft remains a historical read. Reopening it does not permit a
        write or replace fresh preflight. Only local authority is checked here;
        the matching operation already performed all destination reads.
        """
        receipt = inputs.projection.receipt.acceptance
        self._authorize_project(actor, receipt.project_id, edit=True)
        owner = CompanyGroupDraftOwner(
            group_id,
            receipt.project_id,
            receipt.data_version_id,
            receipt.source_workspace_id,
            mapping.destination_binding.workspace_id,
        )
        require_uuid(operation_id, "operation_id")
        choices = tuple(keep_choices)
        # Do not trust caller-carried dependency or review results. Rebuild
        # both from the verified source inputs and shared matching evidence.
        order = build_company_group_order_candidate(
            inputs, mapping, checked.candidate, checked.matches
        )
        if order != checked.order:
            raise MigrationConflictError(
                "Checked company group dependency order changed"
            )
        review = build_company_group_review_candidate(
            checked.candidate,
            checked.matches,
            order,
            choices=choices,
        )
        ownership = build_company_group_operation_ownership(
            inputs,
            mapping,
            checked.candidate,
            review,
            checked.matches,
        )
        reservation = self._run_local(
            lambda: self._reserve(
                inputs,
                mapping,
                checked,
                review,
                ownership,
                owner,
                operation_id,
                expected_revision,
                actor,
            )
        )
        if reservation.replay is not None:
            return self._view(reservation.replay)
        request = reservation.request
        header = company_group_draft_header(
            request, mapping, checked, review, ownership
        )
        # No database owner survives reservation into protected encryption.
        staged = self._evidence.stage(
            request,
            header,
            company_group_draft_rows(checked, review, choices),
        )
        try:
            revision = self._run_local(lambda: self._commit(reservation, staged, actor))
        except BaseException as error:
            self._discard_if_unpublished(request, staged, error=error)
            raise
        if revision.manifest != staged.reference:
            # A retry may lose publication to an identical committed request.
            self._discard_if_unpublished(request, staged)
        return self._view(revision)

    def _reserve(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        checked: CompanyGroupMatchingResult,
        review: CompanyGroupReviewCandidate,
        ownership: CompanyGroupOperationOwnershipCandidate,
        owner: CompanyGroupDraftOwner,
        operation_id: str,
        expected_revision: int | None,
        actor: Actor,
    ) -> _DraftReservation:
        admitted = self._admission.admit(inputs, mapping, actor=actor)
        self._require_checked_authority(admitted, mapping, checked)
        self._authorize_project(actor, owner.project_id, edit=True)
        workspace = admitted.workspace
        request = CompanyGroupDraftRequest(
            owner=owner,
            operation_id=operation_id,
            expected_revision=expected_revision,
            acceptance=inputs.projection.receipt.acceptance,
            projection_hash=review.projection_hash,
            mapping_hash=review.mapping_hash,
            review_hash=review.content_hash,
            order_hash=content_hash(asdict(review.order)),
            ownership_hash=ownership.content_hash,
            context_plan_hashes=review.context_plan_hashes,
            authority=CompanyGroupDraftAuthority(
                destination_binding_hash=admitted.binding.content_hash,
                destination_scope_hash=admitted.binding.scope_hash,
                destination_generation_hash=admitted.binding.generation_hash,
                destination_target_hash=workspace.destination_verified_target_hash,
                destination_read_principal_hash=workspace.destination_verified_read_principal_hash,
                destination_credential_binding_hash=admitted.credential.binding_hash,
                destination_workspace_revision=workspace.revision,
                odoo_major=mapping.destination_choice.selected.odoo_major,
            ),
            totals=review.totals,
        )
        return _DraftReservation(
            admitted, request, self._repository.reserve(request, actor=actor)
        )

    @staticmethod
    def _require_checked_authority(
        admitted: CompanyDestinationMatchingAdmission,
        mapping: CompanyProjectionMapping,
        checked: CompanyGroupMatchingResult,
    ) -> None:
        workspace = admitted.workspace
        if (
            checked.candidate.mapping_hash != admitted.mapping_hash
            or checked.candidate.projection_hash != admitted.source_receipt_hash
            or tuple(item.source_context_hash for item in checked.matches)
            != tuple(context.source.context_hash for context in mapping.contexts)
            or workspace.destination_verified_at is None
        ):
            raise MigrationConflictError(
                "Checked company group draft authority changed"
            )
        model_names = tuple(
            sorted(item.model for item in checked.matches[0].plan.model_matches)
        )
        for context, match in zip(mapping.contexts, checked.matches, strict=True):
            context.require_read_identity(match.read_identity, model_names)
            context.require_read_identity(
                match.final_read_identity, model_names, previous=match.read_identity
            )
            plan = match.plan
            if (
                plan.workspace_id != workspace.workspace_id
                or plan.destination_target_hash
                != workspace.destination_verified_target_hash
                or plan.destination_credential_binding_hash
                != admitted.credential.binding_hash
                or plan.destination_read_principal_hash
                != match.read_identity.principal_hash
                or plan.destination_read_permission_hash
                != match.read_identity.permission_hash
                or plan.destination_read_context_hash
                != context.destination_context_hash
                or match.evidence.destination_binding_hash
                != admitted.binding.content_hash
                or match.evidence.plan_hash != plan.content_hash
                or plan.recorded_at < workspace.destination_verified_at
            ):
                raise MigrationConflictError(
                    "Checked company destination evidence changed; check matching again"
                )

    def _commit(
        self,
        reservation: _DraftReservation,
        staged: CompanyGroupDraftStagedEvidence,
        actor: Actor,
    ) -> CompanyGroupDraftRevision:
        self._authorize_project(actor, reservation.request.owner.project_id, edit=True)
        self._admission.assert_current(reservation.admission, actor=actor)
        return self._repository.commit(
            reservation.request, staged.reference, actor=actor
        )

    def _discard_if_unpublished(
        self,
        request: CompanyGroupDraftRequest,
        staged: CompanyGroupDraftStagedEvidence,
        *,
        error: BaseException | None = None,
    ) -> None:
        # If a local commit's outcome is uncertain, retain the evidence rather
        # than deleting a potentially published manifest. Unpublished staging
        # has a unique artifact ID and can never belong to a competing attempt.
        try:
            referenced = self._run_local(
                lambda: self._repository.manifest_is_referenced(
                    request, staged.reference.artifact_id
                )
            )
            if not referenced:
                self._evidence.discard_unpublished(request.owner.project_id, staged)
        except Exception as cleanup_error:
            if error is not None:
                error.add_note(
                    "Unpublished company group staging could not be safely discarded"
                )
            else:
                raise MigrationConflictError(
                    "The company group draft was saved; its unpublished staging could not be safely discarded"
                ) from cleanup_error

    def load(
        self,
        project_id: str,
        group_id: str,
        *,
        actor: Actor,
        revision: int | None = None,
    ) -> CompanyGroupDraftView:
        """Reopen an exact historical DRAFT without source or destination Odoo I/O."""
        checked = self._run_local(
            lambda: self._load_control(project_id, group_id, actor, revision)
        )
        return self._view(checked)

    def _load_control(
        self,
        project_id: str,
        group_id: str,
        actor: Actor,
        revision: int | None,
    ) -> CompanyGroupDraftRevision:
        self._authorize_project(actor, project_id, edit=False)
        checked = self._repository.get(project_id, group_id, revision=revision)
        owner = checked.request.owner
        for workspace_id in dict.fromkeys(
            (owner.source_workspace_id, owner.destination_workspace_id)
        ):
            context = self._access.require(
                actor, Capability.PROJECT_VIEW, workspace_id=workspace_id
            )
            with bind_workspace_access_context(context):
                self._access.require(
                    actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=workspace_id
                )
                if (
                    context.project_id != owner.project_id
                    or context.data_version_id != owner.data_version_id
                ):
                    raise MigrationConflictError(
                        "Company group draft workspace ownership changed"
                    )
        return checked

    def read_page(
        self,
        project_id: str,
        group_id: str,
        page_number: int,
        *,
        actor: Actor,
        revision: int | None = None,
    ) -> tuple[dict[str, object], ...]:
        """Read one authenticated presentation-only page under actual Project authority."""
        view = self.load(project_id, group_id, actor=actor, revision=revision)
        return self._evidence.read_page(view.revision, view.manifest, page_number)

    def _view(self, revision: CompanyGroupDraftRevision) -> CompanyGroupDraftView:
        return CompanyGroupDraftView(revision, self._evidence.read_manifest(revision))

    def _authorize_project(self, actor: Actor, project_id: str, *, edit: bool) -> None:
        require_uuid(project_id, "project_id")
        self._access.authorization.require(
            actor, Capability.PROJECT_VIEW, project_id=project_id
        )
        self._access.authorization.require(
            actor, Capability.PROTECTED_EVIDENCE_READ, project_id=project_id
        )
        if edit:
            self._access.authorization.require(
                actor, Capability.PROJECT_EDIT, project_id=project_id
            )
            self._access.authorization.require(
                actor, Capability.PROTECTED_EVIDENCE_MANAGE, project_id=project_id
            )
