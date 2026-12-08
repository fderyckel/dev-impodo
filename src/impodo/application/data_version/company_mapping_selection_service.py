"""Publish and reopen exact collectively verified company mappings without approval."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import Protocol

from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationDiscoveryAdmission,
    CompanyDestinationMatchingAdmissionService,
)
from impodo.application.data_version.company_destination_mapping_service import (
    CheckedCompanyDestinationMapping,
    CompanyDestinationDiscovery,
    CompanyDestinationMappingService,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftArtifactReference,
    CompanyGroupDraftAuthority,
    CompanyGroupDraftOwner,
)
from impodo.application.data_version.company_mapping_selection_contracts import (
    CompanyMappingSelectionReceipt,
    CompanyMappingSelectionRequest,
    company_mapping_group_id,
)
from impodo.application.data_version.company_projection_admission import (
    AcceptedArchiveCompanyProjectionAdmission,
    AcceptedGroupProjectionAdmission,
    CompanyProjectionAdmissionService,
)
from impodo.application.odoo_database_binding_service import OdooDatabaseBindingService
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.workspace.access import (
    WorkspaceAccessService,
    bind_workspace_access_context,
)
from impodo.domain.odoo.company_mapping import OdooCompanyMappingPair
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationOperationReplayError,
    require_revision,
    require_uuid,
    utc_now,
)
from impodo.domain.shared.access import Actor, Capability


class CompanyMappingSelectionRepository(Protocol):
    def current(self, owner: CompanyGroupDraftOwner) -> CompanyMappingSelectionReceipt | None: ...

    def precheck(self, owner: CompanyGroupDraftOwner, *, expected_revision: int | None, operation_id: str, actor: Actor) -> CompanyMappingSelectionReceipt | None: ...

    def commit(self, receipt: CompanyMappingSelectionReceipt, *, actor: Actor) -> CompanyMappingSelectionReceipt: ...

    def artifact_is_referenced(self, receipt: CompanyMappingSelectionReceipt) -> bool: ...


class CompanyMappingSelectionEvidence(Protocol):
    def stage(self, request: CompanyMappingSelectionRequest, mapping: CompanyProjectionMapping) -> CompanyGroupDraftArtifactReference: ...

    def read(self, receipt: CompanyMappingSelectionReceipt, source_scope: OdooSourceCompanyScope, binding: OdooDatabaseBinding) -> CompanyProjectionMapping: ...

    def discard_unpublished(self, request: CompanyMappingSelectionRequest, reference: CompanyGroupDraftArtifactReference) -> None: ...


@dataclass(frozen=True, slots=True, repr=False)
class CompanyMappingSelectionView:
    """Authenticated retained decision; later matching still performs fresh destination reads."""

    receipt: CompanyMappingSelectionReceipt
    mapping: CompanyProjectionMapping
    discovery: CompanyDestinationDiscovery


class CompanyMappingSelectionService:
    """One group-owned current mapping before the full group draft exists."""

    def __init__(
        self, access: WorkspaceAccessService, bindings: OdooDatabaseBindingService,
        source: CompanyProjectionAdmissionService, destination: CompanyDestinationMatchingAdmissionService,
        mapping: CompanyDestinationMappingService, repository: CompanyMappingSelectionRepository,
        evidence: CompanyMappingSelectionEvidence, *, local_operation: LocalOperation | None = None,
    ) -> None:
        self._access = access
        self._bindings = bindings
        self._source = source
        self._destination = destination
        self._mapping = mapping
        self._repository = repository
        self._evidence = evidence
        self._run_local = local_operation or direct_local_operation

    def _owner(self, source_workspace_id: str, actor: Actor, *, destination_workspace_id: str | None = None,
               edit: bool = False, archive: AcceptedArchiveCompanyProjectionAdmission | None = None) -> CompanyGroupDraftOwner:
        with bind_workspace_access_context(archive.owner) if archive is not None else nullcontext():
            owner = self._access.require(actor, Capability.PROJECT_VIEW, workspace_id=source_workspace_id)
            with bind_workspace_access_context(owner):
                self._access.require(actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=owner.workspace_id)
                if edit:
                    for capability in (Capability.PROJECT_EDIT, Capability.MAPPING_EDIT, Capability.PROTECTED_EVIDENCE_MANAGE):
                        self._access.require(actor, capability, workspace_id=owner.workspace_id)
        return CompanyGroupDraftOwner(
            company_mapping_group_id(owner.workspace_id), owner.project_id, owner.data_version_id,
            owner.workspace_id, destination_workspace_id or owner.workspace_id,
        )

    def current(self, source_workspace_id: str, *, actor: Actor) -> CompanyMappingSelectionView | None:
        """Reopen the exact retained current mapping without source or destination Odoo calls."""
        receipt = self.current_receipt(source_workspace_id, actor=actor)
        return self.open_current(receipt, actor=actor) if receipt is not None else None

    def current_receipt(self, source_workspace_id: str, *, actor: Actor) -> CompanyMappingSelectionReceipt | None:
        """Read the authorized value-free current receipt, not matching authority."""
        return self._run_local(lambda: self._repository.current(
            self._owner(source_workspace_id, actor)
        ))

    def current_archive(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str,
    ) -> CompanyMappingSelectionView | None:
        """Open a retained archive group's exact mapping with no source Odoo calls."""
        accepted = self._source.admit_archive(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
        )
        receipt = self._run_local(lambda: self._repository.current(
            self._owner(accepted.source_workspace_id, actor, archive=accepted)
        ))
        return self._open(receipt, actor, accepted_archive=accepted) if receipt is not None else None

    def current_archive_receipt(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str,
    ) -> CompanyMappingSelectionReceipt | None:
        """Read only the authorized current mapping receipt, without credential/remote I/O."""
        accepted = self._source.admit_archive(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
        )
        receipt = self._run_local(lambda: self._repository.current(
            self._owner(accepted.source_workspace_id, actor, archive=accepted)
        ))
        if receipt is not None and (
            receipt.request.archive_coordinator != accepted.coordinator
            or receipt.request.acceptance != accepted.receipt
        ):
            raise MigrationConflictError("The saved archive company mapping changed")
        return receipt

    def open_current(self, receipt: CompanyMappingSelectionReceipt, *, actor: Actor) -> CompanyMappingSelectionView:
        """Authenticate selection bytes and re-fence the exact current receipt."""
        return self._open(receipt, actor)

    def _open(self, receipt: CompanyMappingSelectionReceipt, actor: Actor, *,
              accepted_archive: AcceptedArchiveCompanyProjectionAdmission | None = None) -> CompanyMappingSelectionView:
        request = receipt.request
        if request.archive_coordinator is not None:
            archive = accepted_archive or self._source.admit_archive(
                request.owner.project_id, request.owner.data_version_id, actor=actor,
                expected_acceptance_request_hash=request.acceptance.request_hash,
            )
            if archive.coordinator != request.archive_coordinator:
                raise MigrationConflictError("The saved archive company mapping coordinator changed")
            accepted: AcceptedGroupProjectionAdmission = archive
        else:
            if accepted_archive is not None:
                raise MigrationConflictError("The saved mapping does not belong to the archive coordinator")
            accepted = self._source.admit(request.owner.source_workspace_id, actor=actor)
        authority = request.authority

        def destination_control() -> CompanyDestinationDiscoveryAdmission:
            with bind_workspace_access_context(accepted.owner) if isinstance(accepted, AcceptedArchiveCompanyProjectionAdmission) else nullcontext():
                binding = self._bindings.require_recorded_scope(
                    request.owner.destination_workspace_id, OdooDatabaseBindingRole.DESTINATION,
                    scope_hash=authority.destination_scope_hash,
                    expected_binding_hash=authority.destination_binding_hash,
                    actor=actor, capability=Capability.MAPPING_EDIT,
                )
                return self._destination.admit_discovery(accepted, binding, actor=actor)

        admitted = self._run_local(destination_control)
        if accepted.receipt != request.acceptance or CompanyGroupDraftAuthority.from_admission(admitted, odoo_major=accepted.odoo_major) != authority:
            raise MigrationConflictError("The saved company mapping requires a fresh destination review")
        mapping = self._evidence.read(receipt, accepted.scope, admitted.binding)

        def close() -> None:
            self._assert_source_current(accepted, actor)
            self._destination.assert_discovery_current(admitted, actor=actor)
            if self._repository.current(request.owner) != receipt:
                raise MigrationConflictError("The saved company mapping was replaced")

        self._run_local(close)
        return self._view(receipt, mapping, accepted, admitted, actor)

    @staticmethod
    def _view(
        receipt: CompanyMappingSelectionReceipt, mapping: CompanyProjectionMapping,
        accepted: AcceptedGroupProjectionAdmission, admitted: CompanyDestinationDiscoveryAdmission, actor: Actor,
    ) -> CompanyMappingSelectionView:
        return CompanyMappingSelectionView(receipt, mapping, CompanyDestinationDiscovery(
            receipt.request.owner.source_workspace_id, accepted.receipt.request_hash,
            accepted.data_version.optimistic_revision, accepted.scope, admitted.binding,
            admitted.workspace.revision, admitted.credential.binding_hash,
            mapping.destination_choice.discovery, (actor.identity.issuer, actor.identity.subject_id),
        ))

    def confirm(
        self, discovery: CompanyDestinationDiscovery, pairs: Sequence[OdooCompanyMappingPair],
        *, actor: Actor, expected_revision: int | None, operation_id: str,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyMappingSelectionView:
        """Recheck the collective choice once, then publish with immutable receipt CAS."""
        require_not_cancelled(cancellation)
        require_uuid(operation_id, "operation_id")
        if expected_revision is not None:
            require_revision(expected_revision)
        explicit = tuple(sorted(pairs))
        owner, replay = self._run_local(lambda: self._admit_request(discovery, operation_id, expected_revision, actor))
        if replay is not None:
            view = self._open(replay, actor)
            observed = view.discovery
            fresh_discovery = replace(discovery.access, identity=replace(
                discovery.access.identity, observed_at=observed.access.identity.observed_at,
            ))
            if (
                discovery.source_scope != observed.source_scope
                or discovery.acceptance_request_hash != observed.acceptance_request_hash
                or discovery.source_data_version_revision != observed.source_data_version_revision
                or discovery.destination_binding != observed.destination_binding
                or discovery.destination_workspace_revision != observed.destination_workspace_revision
                or discovery.credential_binding_hash != observed.credential_binding_hash
                or fresh_discovery != observed.access
                or view.mapping.reviewed_mapping.pairs != explicit
            ):
                raise MigrationOperationReplayError("Company mapping selection operation meaning changed")
            return view
        checked = self._mapping.check_mapping(discovery, explicit, actor=actor, cancellation=cancellation)
        archive = checked.accepted if isinstance(checked.accepted, AcceptedArchiveCompanyProjectionAdmission) else None
        request = CompanyMappingSelectionRequest(
            owner, operation_id, expected_revision, checked.accepted.receipt,
            checked.mapping.content_hash,
            CompanyGroupDraftAuthority.from_admission(checked.destination, odoo_major=checked.accepted.odoo_major),
            len(explicit),
            archive_coordinator=archive.coordinator if archive is not None else None,
            archive_destination_organization_id=checked.destination.binding.organization_id if archive is not None else None,
            archive_historical_database_scope_hash=archive.scope.choice.database_scope_hash if archive is not None else None,
        )
        require_not_cancelled(cancellation)
        artifact = self._evidence.stage(request, checked.mapping)
        staged = CompanyMappingSelectionReceipt(request, artifact, actor.identity, utc_now())
        try:
            require_not_cancelled(cancellation)
            committed = self._run_local(lambda: self._commit(staged, checked, actor))
        except BaseException as error:
            self._discard_if_unpublished(staged, error=error)
            raise
        if committed.artifact != artifact:
            self._discard_if_unpublished(staged)
            mapping = self._evidence.read(committed, checked.accepted.scope, checked.destination.binding)
        else:
            mapping = checked.mapping
        return self._view(committed, mapping, checked.accepted, checked.destination, actor)

    def _admit_request(self, discovery, operation_id, expected_revision, actor):
        archive = (
            self._source.admit_archive(
                discovery.source_scope.project_id, discovery.source_scope.data_version_id, actor=actor,
                expected_acceptance_request_hash=discovery.acceptance_request_hash,
            )
            if discovery.source_scope.archive_origin is not None else None
        )
        owner = self._owner(discovery.source_workspace_id, actor, destination_workspace_id=discovery.destination_binding.workspace_id, edit=True, archive=archive)
        if (
            discovery.source_scope.project_id != owner.project_id
            or discovery.source_scope.data_version_id != owner.data_version_id
            or discovery._actor != (actor.identity.issuer, actor.identity.subject_id)
        ):
            raise MigrationConflictError("The checked company selection owner changed")
        return owner, self._repository.precheck(owner, expected_revision=expected_revision, operation_id=operation_id, actor=actor)

    def _commit(self, staged: CompanyMappingSelectionReceipt, checked: CheckedCompanyDestinationMapping, actor: Actor) -> CompanyMappingSelectionReceipt:
        self._assert_source_current(checked.accepted, actor)
        self._destination.assert_discovery_current(checked.destination, actor=actor)
        return self._repository.commit(staged, actor=actor)

    def _assert_source_current(self, accepted: AcceptedGroupProjectionAdmission, actor: Actor) -> None:
        if isinstance(accepted, AcceptedArchiveCompanyProjectionAdmission):
            self._source.assert_archive_current(accepted, actor=actor)
        else:
            self._source.assert_current(accepted, actor=actor)

    def _discard_if_unpublished(self, staged: CompanyMappingSelectionReceipt, *, error: BaseException | None = None) -> None:
        try:
            if not self._run_local(lambda: self._repository.artifact_is_referenced(staged)):
                self._evidence.discard_unpublished(staged.request, staged.artifact)
        except Exception as cleanup_error:
            if error is None:
                raise
            # Keep uncertain evidence; never delete a possibly committed artifact.
            error.add_note(f"Unpublished company mapping cleanup failed: {type(cleanup_error).__name__}")
