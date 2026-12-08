"""Compose verified group source capture with the existing workspace read vault."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol

from impodo.adapters.odoo.company_scoped_capture import Json2CompanyScopedCapture
from impodo.adapters.odoo.connectors import Json2Config, Json2ReadConnector
from impodo.adapters.protected_odoo_company_capture import (
    ProtectedOdooCompanyCaptureStore,
)
from impodo.adapters.protected_odoo_source_company_scope import (
    ProtectedOdooSourceCompanyScopeStore,
)
from impodo.adapters.protected_project_evidence_store import (
    ProtectedProjectEvidenceStore,
)
from impodo.application.data_version.company_capture_authoring import (
    derive_reviewed_company_selection_set,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.application.data_version.company_scoped_capture import (
    CompanyScopedCaptureGateway,
    CompanyScopedCaptureService,
)
from impodo.application.data_version.odoo_company_scope import (
    DataVersionOdooCompanyScopeService,
)
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    DataVersionSourcePackageService,
    SourcePackageOrigin,
    SourcePackageState,
)
from impodo.application.odoo_database_binding_service import OdooDatabaseBindingService
from impodo.application.odoo_source_capture_service import OdooSourceCaptureService
from impodo.application.shared.artifacts import DataVersionSourceArtifactStore
from impodo.application.shared.secrets import SecretStore
from impodo.application.workspace.access import (
    WorkspaceAccessService,
    bind_workspace_access_context,
)
from impodo.domain.odoo.company_scoped_capture import (
    OdooCompanyCaptureSelection,
    OdooCompanyScopedCapturePlan,
)
from impodo.domain.odoo.company_source_authoring import (
    CompanySourceAuthoringReview,
    company_source_credential_authority_hash,
)
from impodo.domain.odoo.company_transfer import OdooCompanyTransferAccess
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
)
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.workbench import SourceMode, WorkspaceState
from impodo.web.target_credentials import TargetCredentialRole, get_target_credential

from .page_reads import run_local_operation_sync


class _WorkspaceReader(Protocol):
    def get(self, workspace_id: str) -> WorkspaceState: ...


@dataclass(frozen=True, slots=True, repr=False)
class CompanySourceDiscovery:
    """A transient reviewed choice, not a saved capture or approval."""

    workspace_id: str
    binding_hash: str
    credential_binding_hash: str
    package_revision: int
    access: OdooCompanyTransferAccess = field(repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class CompanySourceStatus:
    """Current exact protected source owner for the existing browser source stage."""

    package: DataVersionSourcePackage = field(repr=False)
    scope: OdooSourceCompanyScope | None = field(repr=False)
    credential_matches: bool


@dataclass(frozen=True, slots=True, repr=False)
class _SourceSession:
    binding: OdooDatabaseBinding
    package: DataVersionSourcePackage
    config: Json2Config | None
    credential_binding_hash: str

    @property
    def authority_hash(self) -> str:
        """Bind the current source key generation to its source database proof."""
        return company_source_credential_authority_hash(self.binding.content_hash, self.credential_binding_hash)

    def require_config(self) -> Json2Config:
        """Fail closed even when Python removes assertions."""
        if self.config is None:
            raise MigrationFoundationError("Review the source checking key before contacting Odoo.")
        return self.config


class CompanySourceCaptureRuntime:
    """Connect group capture to an actual reviewed source, without ordinary writes.

    Every remote phase runs outside local database owners. Only an existing
    reviewed source binding and its source-read credential can discover and
    capture; accepting immutable source evidence does not need the key.
    """

    def __init__(
        self,
        *,
        packages: DataVersionSourcePackageService,
        access: WorkspaceAccessService,
        bindings: OdooDatabaseBindingService,
        workspaces: _WorkspaceReader,
        ordinary_capture: OdooSourceCaptureService,
        secrets: SecretStore,
        artifacts: DataVersionSourceArtifactStore,
        project_evidence: ProtectedProjectEvidenceStore,
        reader_factory: Callable[[Json2Config], Json2ReadConnector] = Json2ReadConnector,
        gateway_factory: Callable[[Json2Config], CompanyScopedCaptureGateway] = Json2CompanyScopedCapture,
    ) -> None:
        self._packages = packages
        self._access = access
        self._bindings = bindings
        self._workspaces = workspaces
        self._ordinary_capture = ordinary_capture
        self._secrets = secrets
        self._reader_factory = reader_factory
        self._gateway_factory = gateway_factory
        self._scopes = DataVersionOdooCompanyScopeService(
            packages, access, bindings, ProtectedOdooSourceCompanyScopeStore(project_evidence),
            local_operation=run_local_operation_sync,
        )
        self._captures = CompanyScopedCaptureService(self._scopes)
        observations = ProtectedOdooCompanyCaptureStore(project_evidence)
        self._publication = CompanyCapturePublicationService(self._scopes, self._captures, artifacts, observations)
        self._verifier = CompanyCaptureEvidenceVerifier(artifacts, observations)

    def _session(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        require_key: bool,
    ) -> _SourceSession:
        def read():
            owner = self._access.require(actor, Capability.SOURCE_CAPTURE, workspace_id=workspace_id)
            with bind_workspace_access_context(owner):
                package = self._packages.repository.get_source_package(owner.data_version_id)
                if (
                    package is None
                    or package.project_id != owner.project_id
                    or package.data_version_id != owner.data_version_id
                    or package.origin is not SourcePackageOrigin.ODOO
                ):
                    raise MigrationFoundationError("The Odoo source DataVersion is unavailable.")
                if not require_key and package.company_acceptance is not None:
                    receipt = package.company_acceptance
                    if receipt.source_workspace_id != workspace_id:
                        raise MigrationConflictError("The accepted source belongs to another workspace.")
                    recorded = self._bindings.require_recorded_scope(
                        workspace_id, OdooDatabaseBindingRole.SOURCE,
                        scope_hash=receipt.database_scope_hash,
                        expected_binding_hash=receipt.source_binding_hash,
                        actor=actor, capability=Capability.SOURCE_CAPTURE,
                    )
                    if (
                        recorded.generation_hash != receipt.generation_hash
                        or recorded.organization_id != receipt.organization_id
                    ):
                        raise MigrationConflictError("The accepted source database review is unavailable.")
                    return _SourceSession(recorded, package, None, "")
                if require_key and package.state is not SourcePackageState.DRAFT:
                    raise MigrationFoundationError("Choose companies in a fresh draft Odoo DataVersion.")
                workspace = self._workspaces.get(workspace_id)
                if (
                    workspace.source_mode is not SourceMode.ODOO
                    or workspace.odoo_connection_mode is None
                ):
                    raise MigrationFoundationError("Configure the exact Odoo source before choosing companies.")
                # A DRAFT may contain an interrupted acceptance. Use the recorded
                # binding for acceptance; the shared freeze transaction decides
                # whether that exact operation is entitled to recover after reset.
                binding_reader = self._bindings.require_current if require_key else self._bindings.get
                binding = binding_reader(
                    workspace_id, OdooDatabaseBindingRole.SOURCE,
                    base_url=workspace.odoo_base_url, database=workspace.odoo_database,
                    actor=actor, capability=Capability.SOURCE_CAPTURE,
                )
                if binding is None:
                    raise MigrationFoundationError("Review this Odoo source database before choosing companies.")
                if not require_key:
                    return _SourceSession(binding, package, None, "")
                credential = get_target_credential(self._secrets, workspace, TargetCredentialRole.READ)
                if credential is None:
                    raise MigrationFoundationError("Enter the source checking key again before choosing companies.")
                return _SourceSession(
                    binding, package,
                    Json2Config(
                        base_url=workspace.odoo_base_url, database=workspace.odoo_database,
                        connection_mode=workspace.odoo_connection_mode.value, api_key=credential.secret,
                    ),
                    credential.binding_hash,
                )
        return run_local_operation_sync(read)

    def _require_same(
        self, workspace_id: str, session: _SourceSession, *, actor: Actor,
    ) -> None:
        current = self._session(workspace_id, actor=actor, require_key=True)
        if (
            current.binding != session.binding
            or current.package.revision != session.package.revision
            or current.package.content_hash != session.package.content_hash
            or current.credential_binding_hash != session.credential_binding_hash
        ):
            raise MigrationConflictError("The source company review changed; check it again.")

    def status(self, workspace_id: str, *, actor: Actor) -> CompanySourceStatus:
        """Read current source-stage status, without contacting Odoo or requiring a key."""
        def read() -> CompanySourceStatus:
            owner = self._access.require(actor, Capability.SOURCE_CAPTURE, workspace_id=workspace_id)
            with bind_workspace_access_context(owner):
                self._access.require(actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=workspace_id)
                session = self._session(workspace_id, actor=actor, require_key=False)
                package = session.package
                ref = package.odoo_company_scope
                if ref is None:
                    return CompanySourceStatus(package, None, False)
                if ref.archive_origin is not None:
                    raise MigrationFoundationError("An archive source cannot be captured from Odoo.")
                scope = self._scopes.protected.read(package.project_id, package.data_version_id, ref)
                if scope.authoring is None or scope.authoring.source_workspace_id != workspace_id:
                    raise MigrationFoundationError("Open the exact authored company source.")
                credential_matches = False
                if package.state is SourcePackageState.DRAFT and not package.datasets:
                    credential = get_target_credential(
                        self._secrets, self._workspaces.get(workspace_id), TargetCredentialRole.READ,
                    )
                    credential_matches = bool(credential and scope.authoring.authority_hash ==
                        company_source_credential_authority_hash(session.binding.content_hash, credential.binding_hash))
                return CompanySourceStatus(package, scope, credential_matches)
        return run_local_operation_sync(read)

    def discover_reviewed(
        self, workspace_id: str, *, expected_selection_set_hash: str,
        expected_package_revision: int, actor: Actor,
    ) -> CompanySourceDiscovery:
        """Reject unsupported ordinary populations before bounded company discovery."""
        session, _ = self._ordinary_review(
            workspace_id, expected_selection_set_hash=expected_selection_set_hash,
            expected_package_revision=expected_package_revision, actor=actor,
        )
        checked = self._reader_factory(session.require_config()).get_company_transfer_access()
        self._require_same(workspace_id, session, actor=actor)
        return CompanySourceDiscovery(workspace_id, session.binding.content_hash,
                                      session.credential_binding_hash, session.package.revision, checked)

    def discover(self, workspace_id: str, *, actor: Actor) -> CompanySourceDiscovery:
        """Read active accessible companies using only the established source key."""
        session = self._session(workspace_id, actor=actor, require_key=True)
        checked = self._reader_factory(session.require_config()).get_company_transfer_access()
        self._require_same(workspace_id, session, actor=actor)
        return CompanySourceDiscovery(
            workspace_id, session.binding.content_hash, session.credential_binding_hash,
            session.package.revision, checked,
        )

    def save_choice(
        self, discovery: CompanySourceDiscovery, selected_ids: Sequence[int], *, actor: Actor,
    ) -> DataVersionSourcePackage:
        """Independently recheck the presented choice before its draft CAS."""
        session = self._session(discovery.workspace_id, actor=actor, require_key=True)
        if (
            session.binding.content_hash != discovery.binding_hash
            or session.credential_binding_hash != discovery.credential_binding_hash
            or session.package.revision != discovery.package_revision
        ):
            raise MigrationConflictError("The source company review changed; check it again.")
        choice = self._reader_factory(session.require_config()).verify_company_transfer_choice(
            discovery.access, selected_ids,
        )
        self._require_same(discovery.workspace_id, session, actor=actor)
        return self._scopes.save(
            session.binding, choice, actor=actor,
            expected_package_revision=discovery.package_revision,
        )

    def prepare(
        self, workspace_id: str, selections: tuple[OdooCompanyCaptureSelection, ...],
        *, expected_package_revision: int, actor: Actor, cancellation: CancellationProbe | None = None,
    ) -> tuple[OdooCompanyScopedCapturePlan, ...]:
        """Use the same checked source context to qualify one complete model set."""
        if not selections or len({item.model for item in selections}) != len(selections):
            raise MigrationFoundationError("Choose distinct Odoo record types to capture.")
        session = self._session(workspace_id, actor=actor, require_key=True)
        plans = self._captures.prepare_many(
            session.binding, self._gateway_factory(session.require_config()), selections=selections,
            expected_package_revision=expected_package_revision, actor=actor,
            cancellation=cancellation,
        )
        self._require_same(workspace_id, session, actor=actor)
        return plans

    def _ordinary_review(
        self, workspace_id: str, *, expected_selection_set_hash: str,
        expected_package_revision: int, actor: Actor,
    ) -> tuple[_SourceSession, CompanySourceAuthoringReview]:
        def local_review() -> tuple[_SourceSession, CompanySourceAuthoringReview]:
            owner = self._access.require(actor, Capability.SOURCE_CAPTURE, workspace_id=workspace_id)
            with bind_workspace_access_context(owner):
                session = self._session(workspace_id, actor=actor, require_key=True)
                if session.package.revision != expected_package_revision:
                    raise MigrationConflictError("The source company review changed; check it again.")
                reviewed = derive_reviewed_company_selection_set(
                    self._ordinary_capture.prepare_assessment(workspace_id, actor=actor),
                    expected_selection_set_hash=expected_selection_set_hash,
                    expected_data_version_id=session.package.data_version_id,
                    expected_credential_binding_hash=session.credential_binding_hash,
                )
                return session, reviewed.snapshot(session.binding, credential_binding_hash=session.credential_binding_hash)
        return run_local_operation_sync(local_review)

    @staticmethod
    def _require_discovery(discovery: CompanySourceDiscovery, session: _SourceSession) -> None:
        if (
            session.binding.content_hash != discovery.binding_hash
            or session.credential_binding_hash != discovery.credential_binding_hash
            or session.package.revision != discovery.package_revision
        ):
            raise MigrationConflictError("The source company review changed; check it again.")

    def save_reviewed_choice(
        self, discovery: CompanySourceDiscovery, selected_ids: Sequence[int], *,
        expected_selection_set_hash: str, actor: Actor,
    ) -> DataVersionSourcePackage:
        """Snapshot exact ordinary choices as protected group-owned source evidence.

        The same source package CAS pins the review and closes ordinary editing;
        later group capture never reinterprets mutable ordinary editor tables.
        """
        def review():
            return self._ordinary_review(
                discovery.workspace_id, expected_selection_set_hash=expected_selection_set_hash,
                expected_package_revision=discovery.package_revision, actor=actor,
            )
        session, authored = review()
        self._require_discovery(discovery, session)
        choice = self._reader_factory(session.require_config()).verify_company_transfer_choice(
            discovery.access, selected_ids,
        )

        def validate() -> None:
            current, current_authored = review()
            self._require_discovery(discovery, current)
            if current.package.content_hash != session.package.content_hash or current_authored != authored:
                raise MigrationConflictError("The reviewed Odoo source plans changed. Reload and check again.")

        return self._scopes.save(
            session.binding, choice, actor=actor,
            expected_package_revision=discovery.package_revision,
            authoring=authored, validate_source_authority=validate,
        )

    def renew_reviewed_choice(
        self, discovery: CompanySourceDiscovery, *, expected_selection_set_hash: str, actor: Actor,
    ) -> DataVersionSourcePackage:
        """Explicitly recheck a replaced key with the same saved model/company choices.

        A different principal cannot restore old authority. A successful
        revision change invalidates previous plans and requires fresh model
        qualification before any source read.
        """
        session = self._session(discovery.workspace_id, actor=actor, require_key=True)
        self._require_discovery(discovery, session)
        admission = self._scopes.admit_capture(
            session.binding, expected_package_revision=discovery.package_revision, actor=actor,
        )
        authored = admission.scope.authoring
        if authored is None or authored.selection_set_hash != expected_selection_set_hash:
            raise MigrationConflictError("Choose the reviewed source companies again.")
        choice = self._reader_factory(session.require_config()).verify_company_transfer_choice(
            discovery.access, admission.scope.choice.selected.context.allowed_company_ids,
        )
        previous = admission.scope.choice.selected
        if replace(choice.selected, identity=replace(
            choice.selected.identity, observed_at=previous.identity.observed_at,
        )) != previous:
            raise MigrationConflictError("Company scope or read authority changed. Start a fresh reviewed source capture.")
        updated = replace(authored, authority_hash=session.authority_hash)
        return self._scopes.save(
            session.binding, choice, actor=actor,
            expected_package_revision=discovery.package_revision, authoring=updated,
            validate_source_authority=lambda: self._require_same(discovery.workspace_id, session, actor=actor),
        )

    def prepare_reviewed(
        self, workspace_id: str, *, expected_selection_set_hash: str,
        expected_package_revision: int, actor: Actor, cancellation: CancellationProbe | None = None,
    ) -> tuple[OdooCompanyScopedCapturePlan, ...]:
        """Qualify only the exact immutable source-authoring commitment."""
        require_not_cancelled(cancellation)
        session = self._session(workspace_id, actor=actor, require_key=True)
        plans = self._captures.prepare_many(
            session.binding, self._gateway_factory(session.require_config()),
            selections=None, actor=actor, expected_package_revision=expected_package_revision,
            cancellation=cancellation, source_authority_hash=session.authority_hash,
            expected_reviewed_selection_hash=expected_selection_set_hash,
        )
        self._require_same(workspace_id, session, actor=actor)
        require_not_cancelled(cancellation)
        return plans

    def publish_reviewed(
        self, workspace_id: str, plans: tuple[OdooCompanyScopedCapturePlan, ...], *,
        expected_selection_set_hash: str, actor: Actor, cancellation: CancellationProbe | None = None,
    ) -> DataVersionSourcePackage:
        """Publish the durable authored set under its original read authority.

        The credential is checked again in the final local CAS operation. The
        vault and package store are separate stores: the commitment does not
        assert a cross-store transaction with independent credential deletion.
        A subsequent active read requires the same generation or explicit renewal.
        """
        require_not_cancelled(cancellation)
        session = self._session(workspace_id, actor=actor, require_key=True)
        return self._publication.publish(
            session.binding, self._gateway_factory(session.require_config()), plans, actor=actor,
            cancellation=cancellation, source_authority_hash=session.authority_hash,
            expected_reviewed_selection_hash=expected_selection_set_hash,
            validate_source_authority=lambda: self._require_same(workspace_id, session, actor=actor),
        )

    def publish(
        self, workspace_id: str, plans: tuple[OdooCompanyScopedCapturePlan, ...],
        *, actor: Actor, cancellation: CancellationProbe | None = None,
    ) -> DataVersionSourcePackage:
        """Only the shared authenticated publisher may promote the reviewed set."""
        require_not_cancelled(cancellation)
        session = self._session(workspace_id, actor=actor, require_key=True)
        return self._publication.publish(
            session.binding, self._gateway_factory(session.require_config()), plans, actor=actor,
            cancellation=cancellation,
        )

    def accept(
        self, workspace_id: str, *, expected_data_version_revision: int,
        expected_package_revision: int, operation_id: str, actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> DataVersionSourcePackage:
        """Freeze verified company evidence without source Odoo or a source key."""
        session = self._session(workspace_id, actor=actor, require_key=False)
        return self._scopes.accept_capture_set(
            session.binding, self._verifier, actor=actor,
            expected_data_version_revision=expected_data_version_revision,
            expected_package_revision=expected_package_revision,
            operation_id=operation_id, cancellation=cancellation,
        )
