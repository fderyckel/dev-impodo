"""Explicit recovery of complete local saved-data read claims with OS proof."""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from typing import Protocol

from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.domain.odoo_saved_data_retention import (
    SavedOdooReadHolder,
    SavedOdooReadUseEvidence,
    SavedOdooReadUseRecovery,
)
from impodo.domain.project.foundation import MigrationConflictError, require_hash
from impodo.domain.shared.access import Actor, ActorIdentity, Capability


class ReadHolderAuthority(Protocol):
    """An OS-owned lock before registration and exact exclusive proof at recovery."""

    def create(self) -> AbstractContextManager[SavedOdooReadHolder]: ...

    def recover(self, holder: SavedOdooReadHolder) -> AbstractContextManager[None]: ...


def hold_saved_read(
    authority: ReadHolderAuthority | None,
) -> AbstractContextManager[SavedOdooReadHolder | None]:
    """Use the assigned local authority, or retain an unproved protective claim."""
    return authority.create() if authority is not None else nullcontext(None)


class ReadUseRecoveryRepository(Protocol):
    """Exact metadata and the atomic release/audit command."""

    def list_read_uses(
        self, project_id: str, saved_data_id: str, version_number: int,
        *, limit: int = 50, offset: int = 0,
    ) -> tuple[SavedOdooReadUseEvidence, ...]: ...

    def get_read_use(
        self, project_id: str, saved_data_id: str, version_number: int, use_id: str,
    ) -> tuple[SavedOdooReadUseEvidence, object | None, SavedOdooReadUseRecovery | None]: ...

    def recover_read_use(
        self, evidence: SavedOdooReadUseEvidence, *, actor: ActorIdentity,
    ) -> SavedOdooReadUseRecovery: ...


class SavedOdooReadUseRecoveryService:
    """Release only an explicitly reviewed inactive local holder, never time-based."""

    def __init__(
        self, repository: ReadUseRecoveryRepository, access: WorkspaceAccessService,
        authority: ReadHolderAuthority, *, local_operation: LocalOperation | None = None,
    ) -> None:
        self.repository = repository
        self.access = access
        self.authority = authority
        self._run_local = local_operation or direct_local_operation

    def _authorize(self, project_id: str, actor: Actor) -> None:
        for capability in (
            Capability.PROJECT_EDIT, Capability.DATA_VERSION_EDIT, Capability.PROTECTED_EVIDENCE_MANAGE,
        ):
            self.access.authorization.require(actor, capability, project_id=project_id)

    def _owner(self, evidence: SavedOdooReadUseEvidence, actor: Actor, *, complete_group: bool = False) -> None:
        for claim in evidence.claims if complete_group else (evidence.claim,):
            owner = self.access.require(actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=claim.workspace_id)
            if (owner.project_id, owner.data_version_id) != (claim.project_id, claim.data_version_id):
                raise MigrationConflictError("The protected saved-data read owner changed")

    def review(
        self, project_id: str, saved_data_id: str, version_number: int, *,
        actor: Actor, limit: int = 50, offset: int = 0,
    ) -> tuple[SavedOdooReadUseEvidence, ...]:
        """Read bounded active claims; do not probe lock status or release anything."""
        def read():
            self._authorize(project_id, actor)
            uses = self.repository.list_read_uses(
                project_id, saved_data_id, version_number, limit=limit, offset=offset,
            )
            if uses:
                self._owner(uses[0], actor)
                first = uses[0].claim
                if any(
                    (item.claim.workspace_id, item.claim.data_version_id, item.claim.version_hash)
                    != (first.workspace_id, first.data_version_id, first.version_hash)
                    for item in uses
                ):
                    raise MigrationConflictError("Saved-data read evidence has inconsistent ownership")
            return uses
        return self._run_local(read)

    def recover(
        self, project_id: str, saved_data_id: str, version_number: int, use_id: str, *,
        expected_evidence_hash: str, actor: Actor,
    ) -> SavedOdooReadUseRecovery:
        """Hold verified exclusive lock through exact durable release and audit."""
        require_hash(expected_evidence_hash, "read_use_evidence_hash")

        def admit():
            self._authorize(project_id, actor)
            evidence, released, previous = self.repository.get_read_use(
                project_id, saved_data_id, version_number, use_id,
            )
            self._owner(evidence, actor, complete_group=True)
            if evidence.content_hash != expected_evidence_hash or evidence.holder is None:
                raise MigrationConflictError("This saved-data read has no exact recoverable holder proof")
            if previous is not None:
                if (previous.actor.issuer, previous.actor.subject_id) != (actor.identity.issuer, actor.identity.subject_id):
                    raise MigrationConflictError("This recovery belongs to another authorized action")
            elif released is not None:
                raise MigrationConflictError("This saved-data read has already finished")
            return evidence, previous

        evidence, previous = self._run_local(admit)
        if previous is not None:
            return previous
        holder = evidence.holder
        if holder is None:
            raise MigrationConflictError("This saved-data read has no recoverable holder proof")
        with self.authority.recover(holder):
            def release():
                current, replay = admit()
                if current != evidence:
                    raise MigrationConflictError("The saved-data holder proof changed")
                return replay or self.repository.recover_read_use(current, actor=actor.identity)
            return self._run_local(release)
