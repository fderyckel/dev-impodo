"""Read and explicitly map the reviewed destination of an accepted company group."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationDiscoveryAdmission,
    CompanyDestinationMatchingAdmissionService,
)
from impodo.application.data_version.company_projection_admission import (
    AcceptedArchiveCompanyProjectionAdmission,
    AcceptedGroupProjectionAdmission,
    CompanyProjectionAdmissionService,
)
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.domain.odoo.company_mapping import (
    OdooCompanyMappingPair,
    OdooReviewedCompanyMapping,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_transfer import (
    OdooCompanyTransferAccess,
    OdooVerifiedCompanyChoice,
)
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_database_binding import OdooDatabaseBinding
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.workbench import WorkspaceState


class CompanyDestinationChoiceReader(Protocol):
    """Use only public verified company read choices."""

    def get_company_transfer_access(self) -> OdooCompanyTransferAccess: ...

    def verify_company_transfer_choice(
        self, discovery: OdooCompanyTransferAccess, selected_ids: Sequence[int]
    ) -> OdooVerifiedCompanyChoice: ...


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationDiscovery:
    """Transient protected choices, not credentials or a persisted mapping."""

    source_workspace_id: str
    acceptance_request_hash: str
    source_data_version_revision: int
    source_scope: OdooSourceCompanyScope = field(repr=False)
    destination_binding: OdooDatabaseBinding = field(repr=False)
    destination_workspace_revision: int
    credential_binding_hash: str
    access: OdooCompanyTransferAccess = field(repr=False)
    _actor: tuple[str, str] = field(repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class CheckedCompanyDestinationMapping:
    """The exact just-checked mapping and its local admission for publication."""

    mapping: CompanyProjectionMapping
    accepted: AcceptedGroupProjectionAdmission
    destination: CompanyDestinationDiscoveryAdmission


class CompanyDestinationMappingService:
    """Create a protected explicit company mapping without saving a draft or writing Odoo."""

    def __init__(
        self,
        source: CompanyProjectionAdmissionService,
        destination: CompanyDestinationMatchingAdmissionService,
        reader_factory: Callable[[WorkspaceState, str], CompanyDestinationChoiceReader],
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self._source = source
        self._destination = destination
        self._reader = reader_factory
        self._run_local = local_operation or direct_local_operation

    @staticmethod
    def _actor_key(actor: Actor) -> tuple[str, str]:
        return actor.identity.issuer, actor.identity.subject_id

    @staticmethod
    def _require_access(
        access: OdooCompanyTransferAccess,
        accepted: AcceptedGroupProjectionAdmission,
        admitted: CompanyDestinationDiscoveryAdmission,
    ) -> None:
        identity = access.identity
        if (
            access.odoo_major != accepted.odoo_major
            or identity.target_hash
            != admitted.workspace.destination_verified_target_hash
            or identity.target_hash
            == accepted.scope.choice.selected.identity.target_hash
            or identity.principal_hash
            != admitted.workspace.destination_verified_read_principal_hash
            or identity.readable_models != ("res.company",)
        ):
            raise MigrationConflictError(
                "The reviewed destination company access changed; check it again"
            )

    def _finish(
        self,
        accepted: AcceptedGroupProjectionAdmission,
        admitted: CompanyDestinationDiscoveryAdmission,
        actor: Actor,
        cancellation: CancellationProbe | None,
    ) -> None:
        require_not_cancelled(cancellation)

        def check() -> None:
            if isinstance(accepted, AcceptedArchiveCompanyProjectionAdmission):
                self._source.assert_archive_current(accepted, actor=actor)
            else:
                self._source.assert_current(accepted, actor=actor)
            self._destination.assert_discovery_current(admitted, actor=actor)

        # Both closing checks are local only; share their owners, then release.
        self._run_local(check)
        require_not_cancelled(cancellation)

    def discover(
        self,
        source_workspace_id: str,
        destination_binding: OdooDatabaseBinding,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyDestinationDiscovery:
        """Read the selected destination's active visible choices using its normal vault key."""
        require_not_cancelled(cancellation)
        accepted = self._source.admit(source_workspace_id, actor=actor)
        return self._discover_admitted(accepted, destination_binding, actor=actor, cancellation=cancellation)

    def discover_archive(
        self, project_id: str, data_version_id: str, destination_binding: OdooDatabaseBinding,
        *, actor: Actor, expected_acceptance_request_hash: str,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyDestinationDiscovery:
        """Review the exact archive-owned separately verified destination."""
        require_not_cancelled(cancellation)
        accepted = self._source.admit_archive(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
        )
        return self._discover_admitted(accepted, destination_binding, actor=actor, cancellation=cancellation)

    def _discover_admitted(self, accepted: AcceptedGroupProjectionAdmission, destination_binding: OdooDatabaseBinding,
                           *, actor: Actor, cancellation: CancellationProbe | None) -> CompanyDestinationDiscovery:
        admitted = self._destination.admit_discovery(
            accepted, destination_binding, actor=actor
        )
        require_not_cancelled(cancellation)
        access = self._reader(
            admitted.workspace, admitted.credential.secret
        ).get_company_transfer_access()
        self._require_access(access, accepted, admitted)
        self._finish(accepted, admitted, actor, cancellation)
        return CompanyDestinationDiscovery(
            accepted.source_workspace_id,
            accepted.receipt.request_hash,
            accepted.data_version.optimistic_revision,
            accepted.scope,
            admitted.binding,
            admitted.workspace.revision,
            admitted.credential.binding_hash,
            access,
            self._actor_key(actor),
        )

    def verify_mapping(
        self,
        discovery: CompanyDestinationDiscovery,
        pairs: Sequence[OdooCompanyMappingPair],
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyProjectionMapping:
        """Independently re-read the exact selected subset before using an explicit mapping."""
        return self.check_mapping(discovery, pairs, actor=actor, cancellation=cancellation).mapping

    def admit_current_discovery(
        self, discovery: CompanyDestinationDiscovery, *, actor: Actor,
    ) -> tuple[AcceptedGroupProjectionAdmission, CompanyDestinationDiscoveryAdmission]:
        """Resolve the exact accepted source and reviewed destination without Odoo calls."""
        if discovery._actor != self._actor_key(actor):
            raise MigrationConflictError("Company destination discovery actor changed")
        accepted = (
            self._source.admit_archive(
                discovery.source_scope.project_id, discovery.source_scope.data_version_id, actor=actor,
                expected_acceptance_request_hash=discovery.acceptance_request_hash,
            )
            if discovery.source_scope.archive_origin is not None
            else self._source.admit(discovery.source_workspace_id, actor=actor)
        )
        if (
            accepted.source_workspace_id != discovery.source_workspace_id
            or accepted.receipt.request_hash != discovery.acceptance_request_hash
            or accepted.data_version.optimistic_revision
            != discovery.source_data_version_revision
            or accepted.scope != discovery.source_scope
        ):
            raise MigrationConflictError(
                "The accepted company source changed; check it again"
            )
        admitted = self._destination.admit_discovery(
            accepted, discovery.destination_binding, actor=actor
        )
        if (
            admitted.binding != discovery.destination_binding
            or admitted.workspace.revision != discovery.destination_workspace_revision
            or admitted.credential.binding_hash != discovery.credential_binding_hash
        ):
            raise MigrationConflictError(
                "The reviewed company destination changed; check it again"
            )
        self._require_access(discovery.access, accepted, admitted)
        return accepted, admitted

    def check_mapping(
        self, discovery: CompanyDestinationDiscovery, pairs: Sequence[OdooCompanyMappingPair],
        *, actor: Actor, cancellation: CancellationProbe | None = None,
    ) -> CheckedCompanyDestinationMapping:
        """Check the selected subset, preserving the same admission for durable selection."""
        require_not_cancelled(cancellation)
        accepted, admitted = self.admit_current_discovery(discovery, actor=actor)
        explicit = tuple(pairs)
        source_ids = accepted.scope.choice.selected.context.allowed_company_ids
        mapped_source = tuple(pair.source_company_id for pair in explicit)
        mapped_destination = tuple(pair.destination_company_id for pair in explicit)
        if (
            len(explicit) != len(source_ids)
            or set(mapped_source) != set(source_ids)
            or len(set(mapped_destination)) != len(explicit)
        ):
            raise MigrationConflictError(
                "Map every selected company to a distinct existing company"
            )
        # Validate existence and available ancestry without assuming a new checked
        # subset. The public connector obtains fresh selected evidence next.
        selected_ids = discovery.access.choose_company_context(mapped_destination)
        require_not_cancelled(cancellation)
        choice = self._reader(
            admitted.workspace, admitted.credential.secret
        ).verify_company_transfer_choice(
            discovery.access,
            selected_ids,
        )
        self._require_access(choice.discovery, accepted, admitted)
        self._require_access(choice.selected, accepted, admitted)
        if choice.database_scope_hash != admitted.binding.scope_hash:
            raise MigrationConflictError("The verified destination database changed")
        reviewed = OdooReviewedCompanyMapping(
            accepted.scope, admitted.binding, choice, explicit
        )
        mapping = CompanyProjectionMapping(
            accepted.scope,
            accepted.receipt.package_hash,
            accepted.receipt.request_hash,
            reviewed,
            admitted.binding,
            choice,
            source_scope_hash=accepted.receipt.scope_hash,
        )
        self._finish(accepted, admitted, actor, cancellation)
        return CheckedCompanyDestinationMapping(mapping, accepted, admitted)
