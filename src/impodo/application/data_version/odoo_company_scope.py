"""Save an explicitly verified company choice against one draft DataVersion."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Protocol

from impodo.application.data_version.company_acceptance_receipt import (
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    DataVersionSourcePackageService,
    SourcePackageDataset,
    SourcePackageOrigin,
    SourcePackageState,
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
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_MANIFEST_KEY,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo.company_source_authoring import CompanySourceAuthoringReview
from impodo.domain.odoo.company_transfer import OdooVerifiedCompanyChoice
from impodo.domain.odoo.source_company_scope import (
    OdooSourceCompanyScope,
    OdooSourceCompanyScopeReference,
)
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    FaultInjector,
    MigrationConflictError,
    MigrationFoundationError,
    require_revision,
    require_uuid,
    utc_now,
)
from impodo.domain.shared.access import Actor, Capability


class OdooSourceCompanyScopeStore(Protocol):
    """Store the bounded restricted payload separately from package metadata."""

    def put(self, scope: OdooSourceCompanyScope) -> OdooSourceCompanyScopeReference:
        """Return an authenticated reference for an immutable candidate."""
        ...

    def read(
        self,
        project_id: str,
        data_version_id: str,
        reference: OdooSourceCompanyScopeReference,
    ) -> OdooSourceCompanyScope:
        """Read only the exact authenticated DataVersion evidence."""
        ...


@dataclass(frozen=True, slots=True)
class OdooCompanyCaptureAdmission:
    """Exact decrypted scope and current draft reference for one capture attempt."""

    scope: OdooSourceCompanyScope = field(repr=False)
    reference: OdooSourceCompanyScopeReference
    package_revision: int


class DataVersionOdooCompanyScopeService:
    """Own the protected draft choice and exact internal capture admission.

    Remote verification and reads happen outside these bounded local commands.
    This service promotes captured model sets and accepts authenticated
    immutable company evidence. It never admits an Odoo write.
    """

    def __init__(
        self,
        packages: DataVersionSourcePackageService,
        access: WorkspaceAccessService,
        bindings: OdooDatabaseBindingService,
        protected: OdooSourceCompanyScopeStore,
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self.packages = packages
        self.access = access
        self.bindings = bindings
        self.protected = protected
        self._run_local = local_operation or direct_local_operation

    def save(
        self,
        binding: OdooDatabaseBinding,
        choice: OdooVerifiedCompanyChoice,
        *,
        expected_package_revision: int,
        actor: Actor,
        authoring: CompanySourceAuthoringReview | None = None,
        validate_source_authority: Callable[[], None] | None = None,
    ) -> DataVersionSourcePackage:
        """Publish the explicit selection only if the reviewed draft is current."""
        expected_package_revision = require_revision(
            expected_package_revision, "expected_package_revision",
        )
        if authoring is not None:
            authoring.require_binding(binding.workspace_id, binding.content_hash)
            if validate_source_authority is None:
                raise MigrationConflictError("Review the source checking key before saving its company choice.")
        scope, current = self._run_local(
            lambda: self._admit(binding, choice, expected_package_revision, actor, authoring)
        )
        # Once a reviewed group scope exists its ordinary authoring evidence
        # cannot be discarded by the explicit internal capture entry point.
        if current.odoo_company_scope is not None:
            previous = self.protected.read(current.project_id, current.data_version_id, current.odoo_company_scope)
            if previous.authoring is not None and (
                authoring is None
                or authoring != replace(previous.authoring, authority_hash=authoring.authority_hash)
            ):
                raise MigrationConflictError("The saved company source requires its exact reviewed model choices.")
        reference = self.protected.put(scope)
        return self._run_local(
            lambda: self._publish(binding, choice, reference, expected_package_revision, actor,
                                  authoring, validate_source_authority)
        )

    def _admit(
        self,
        binding: OdooDatabaseBinding,
        choice: OdooVerifiedCompanyChoice,
        expected_package_revision: int,
        actor: Actor,
        authoring: CompanySourceAuthoringReview | None,
    ) -> tuple[OdooSourceCompanyScope, DataVersionSourcePackage]:
        owner = self.access.require(
            actor, Capability.SOURCE_CAPTURE, workspace_id=binding.workspace_id,
        )
        with bind_workspace_access_context(owner):
            for capability in (Capability.DATA_VERSION_EDIT, Capability.PROTECTED_EVIDENCE_MANAGE):
                self.access.require(actor, capability, workspace_id=owner.workspace_id)
            if (
                binding.role is not OdooDatabaseBindingRole.SOURCE
                or binding.project_id != owner.project_id
                or choice.database_scope_hash != binding.scope_hash
            ):
                raise MigrationFoundationError("The company choice belongs to another Odoo source.")
            self.bindings.assert_current(binding, actor=actor, capability=Capability.SOURCE_CAPTURE)
            current = self.packages.repository.get_source_package(owner.data_version_id)
            if (
                current is None
                or current.data_version_id != owner.data_version_id
                or current.project_id != owner.project_id
                or current.origin is not SourcePackageOrigin.ODOO
                or current.state is not SourcePackageState.DRAFT
            ):
                raise MigrationFoundationError("Choose companies in a draft Odoo DataVersion.")
            if current.odoo_company_scope is not None and current.odoo_company_scope.archive_origin is not None:
                raise MigrationFoundationError("An archived company source cannot be used for live capture.")
            if current.revision != expected_package_revision:
                raise MigrationConflictError("Source package changed; reload and retry")
        return OdooSourceCompanyScope(
            owner.project_id, owner.data_version_id, binding.generation_hash, choice, authoring,
        ), current

    def _publish(
        self,
        binding: OdooDatabaseBinding,
        choice: OdooVerifiedCompanyChoice,
        reference: OdooSourceCompanyScopeReference,
        expected_package_revision: int,
        actor: Actor,
        authoring: CompanySourceAuthoringReview | None,
        validate_source_authority: Callable[[], None] | None,
    ) -> DataVersionSourcePackage:
        # Recheck authorization, database authority, lineage and the draft
        # revision after artifact I/O, with no retained database owner across it.
        scope, current = self._admit(binding, choice, expected_package_revision, actor, authoring)
        if scope.content_hash != reference.logical_hash:
            raise MigrationConflictError("Source company choice changed; reload and retry")
        if validate_source_authority is not None:
            validate_source_authority()
        if current.odoo_company_scope == reference:
            return current
        return self.packages.replace_draft(
            replace(
                current,
                revision=current.revision + 1,
                odoo_company_scope=reference,
                datasets=(),
                updated_at=utc_now(),
            ),
            actor=actor,
            expected_package_revision=expected_package_revision,
        )

    def admit_capture(
        self,
        binding: OdooDatabaseBinding,
        *,
        expected_package_revision: int,
        actor: Actor,
        publish: bool = False,
    ) -> OdooCompanyCaptureAdmission:
        """Authorize the current protected choice before any remote capture work."""
        expected_package_revision = require_revision(expected_package_revision)
        package = self._run_local(
            lambda: self._capture_package(binding, expected_package_revision, actor, publish=publish)
        )
        reference = package.odoo_company_scope
        if reference is None:
            raise MigrationFoundationError("Choose the source companies before capturing records.")
        if reference.archive_origin is not None:
            raise MigrationFoundationError("An archived company source cannot be used for live capture.")
        scope = self.protected.read(package.project_id, package.data_version_id, reference)
        if (
            scope.project_id != package.project_id
            or scope.data_version_id != package.data_version_id
            or scope.content_hash != reference.logical_hash
            or scope.generation_hash != binding.generation_hash
            or scope.choice.database_scope_hash != binding.scope_hash
        ):
            raise MigrationConflictError("The source company authority changed. Review the source again.")
        if scope.authoring is not None:
            scope.authoring.require_binding(binding.workspace_id, binding.content_hash)
        admission = OdooCompanyCaptureAdmission(scope, reference, package.revision)
        self.assert_capture_current(binding, admission, actor=actor, publish=publish)
        return admission

    def assert_capture_current(
        self,
        binding: OdooDatabaseBinding,
        admission: OdooCompanyCaptureAdmission,
        *,
        actor: Actor,
        publish: bool = False,
    ) -> None:
        """Discard candidates if the local choice or database authority changed."""
        package = self._run_local(
            lambda: self._capture_package(binding, admission.package_revision, actor, publish=publish)
        )
        self._require_capture_package(binding, admission, package)

    @staticmethod
    def _require_capture_package(
        binding: OdooDatabaseBinding,
        admission: OdooCompanyCaptureAdmission,
        package: DataVersionSourcePackage,
    ) -> None:
        if (
            package.project_id != admission.scope.project_id
            or package.data_version_id != admission.scope.data_version_id
            or package.odoo_company_scope != admission.reference
            or admission.scope.content_hash != admission.reference.logical_hash
            or binding.generation_hash != admission.scope.generation_hash
            or binding.scope_hash != admission.scope.choice.database_scope_hash
        ):
            raise MigrationConflictError("The source company choice changed. Review the capture plan again.")
        if admission.scope.authoring is not None:
            admission.scope.authoring.require_binding(binding.workspace_id, binding.content_hash)

    def _capture_package(
        self,
        binding: OdooDatabaseBinding,
        expected_package_revision: int,
        actor: Actor,
        *,
        publish: bool = False,
    ) -> DataVersionSourcePackage:
        owner = self.access.require(actor, Capability.SOURCE_CAPTURE, workspace_id=binding.workspace_id)
        with bind_workspace_access_context(owner):
            for capability in (Capability.DATA_VERSION_EDIT, Capability.PROTECTED_EVIDENCE_READ):
                self.access.require(actor, capability, workspace_id=owner.workspace_id)
            if publish:
                self.access.require(actor, Capability.PROTECTED_EVIDENCE_MANAGE, workspace_id=owner.workspace_id)
            if binding.role is not OdooDatabaseBindingRole.SOURCE or binding.project_id != owner.project_id:
                raise MigrationFoundationError("The company choice belongs to another Odoo source.")
            self.bindings.assert_current(binding, actor=actor, capability=Capability.SOURCE_CAPTURE)
            package = self.packages.repository.get_source_package(owner.data_version_id)
        if (
            package is None or package.project_id != owner.project_id
            or package.data_version_id != owner.data_version_id
            or package.origin is not SourcePackageOrigin.ODOO
            or package.state is not SourcePackageState.DRAFT
            or package.odoo_company_scope is None
            or package.revision != expected_package_revision
        ):
            raise MigrationConflictError("The source company choice changed. Review the capture plan again.")
        return package

    def publish_capture_set(
        self,
        binding: OdooDatabaseBinding,
        admission: OdooCompanyCaptureAdmission,
        datasets: tuple[SourcePackageDataset, ...],
        *,
        actor: Actor,
        validate_source_authority: Callable[[], None] | None = None,
        source_authority_hash: str | None = None,
    ) -> DataVersionSourcePackage:
        """Promote a complete authenticated candidate set in one local draft CAS."""
        if not datasets:
            raise MigrationFoundationError("Choose at least one company capture model")

        def publish() -> DataVersionSourcePackage:
            current = self._capture_package(
                binding, admission.package_revision, actor, publish=True,
            )
            self._require_capture_package(binding, admission, current)
            if admission.scope.authoring is not None:
                admission.scope.authoring.require_authority(source_authority_hash)
                admission.scope.authoring.require_model_set([
                    OdooCompanyCaptureManifest.from_dict(item.manifest.get(COMPANY_CAPTURE_MANIFEST_KEY)).model
                    for item in datasets
                ])
                if validate_source_authority is None:
                    raise MigrationConflictError("Review the source checking key before publishing company capture.")
                validate_source_authority()
            return self.packages.replace_draft(
                replace(current, revision=current.revision + 1, datasets=datasets, updated_at=utc_now()),
                actor=actor,
                expected_package_revision=current.revision,
            )

        return self._run_local(publish)

    def accept_capture_set(
        self,
        binding: OdooDatabaseBinding,
        verifier: CompanyCaptureEvidenceVerifier,
        *,
        expected_data_version_revision: int,
        expected_package_revision: int,
        operation_id: str,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
        fault: FaultInjector | None = None,
    ) -> DataVersionSourcePackage:
        """Accept complete company evidence without opening an Odoo connection.

        Authenticate immutable bytes outside the local database owner. Recheck
        authorization and the exact revision before reserving the durable
        freeze. A retry uses the captured generation, not a new source review.
        """
        require_revision(expected_data_version_revision, "expected_data_version_revision")
        require_revision(expected_package_revision, "expected_package_revision")
        require_uuid(operation_id, "operation_id")
        require_not_cancelled(cancellation)

        def admit() -> tuple[DataVersionSourcePackage, CompanySourceAcceptanceReceipt]:
            return self._acceptance_inputs(
                binding,
                expected_data_version_revision=expected_data_version_revision,
                expected_package_revision=expected_package_revision,
                operation_id=operation_id,
                actor=actor,
            )

        package, receipt = self._run_local(admit)
        reference = package.odoo_company_scope
        if reference is None:
            raise MigrationFoundationError("Choose and capture the source companies before acceptance.")
        scope = self.protected.read(package.project_id, package.data_version_id, reference)
        if scope.authoring is not None:
            scope.authoring.require_binding(binding.workspace_id, binding.content_hash)
        self._require_capture_package(
            binding,
            OdooCompanyCaptureAdmission(scope, reference, expected_package_revision),
            package,
        )
        verifier.verify(package, scope, cancellation=cancellation)
        require_not_cancelled(cancellation)

        def accept() -> DataVersionSourcePackage:
            current, current_receipt = admit()
            if current_receipt != receipt or current.content_hash != package.content_hash:
                raise MigrationConflictError("Company capture changed; reload and review before accepting it.")
            require_not_cancelled(cancellation)
            return self.packages.repository.freeze_company_source_package(
                receipt.data_version_id,
                receipt=receipt,
                expected_data_version_revision=expected_data_version_revision,
                expected_package_revision=expected_package_revision,
                operation_id=operation_id,
                request_hash=receipt.request_hash,
                actor=actor,
                fault=fault,
            )

        return self._run_local(accept)

    def _acceptance_inputs(
        self,
        binding: OdooDatabaseBinding,
        *,
        expected_data_version_revision: int,
        expected_package_revision: int,
        operation_id: str,
        actor: Actor,
    ) -> tuple[DataVersionSourcePackage, CompanySourceAcceptanceReceipt]:
        owner = self.access.require(
            actor, Capability.SOURCE_CAPTURE, workspace_id=binding.workspace_id,
        )
        with bind_workspace_access_context(owner):
            for capability in (
                Capability.DATA_VERSION_EDIT,
                Capability.PROTECTED_EVIDENCE_READ,
                Capability.PROTECTED_EVIDENCE_MANAGE,
            ):
                self.access.require(actor, capability, workspace_id=owner.workspace_id)
            if binding.role is not OdooDatabaseBindingRole.SOURCE or binding.project_id != owner.project_id:
                raise MigrationFoundationError("The company choice belongs to another Odoo source.")
            # A completed or interrupted acceptance can refer to an historical
            # generation. Authenticate the recorded review here; persistence
            # fences new acceptance against the current generation atomically.
            self.bindings.assert_recorded(binding, actor=actor, capability=Capability.SOURCE_CAPTURE)
            package = self.packages.repository.get_source_package(owner.data_version_id)
            if (
                package is None or package.project_id != owner.project_id
                or package.data_version_id != owner.data_version_id
                or package.odoo_company_scope is None
                or package.origin is not SourcePackageOrigin.ODOO
            ):
                raise MigrationFoundationError("Capture all reviewed source companies before acceptance.")
            if package.state is SourcePackageState.DRAFT and package.revision != expected_package_revision:
                raise MigrationConflictError("Company capture changed; reload and review before accepting it.")
            if not package.datasets:
                raise MigrationFoundationError("Capture all reviewed source companies before acceptance.")
            receipt = CompanySourceAcceptanceReceipt(
                project_id=owner.project_id,
                data_version_id=owner.data_version_id,
                package_revision=expected_package_revision,
                package_hash=package.content_hash,
                scope_hash=package.odoo_company_scope.logical_hash,
                generation_hash=binding.generation_hash,
                database_scope_hash=binding.scope_hash,
                source_binding_hash=binding.content_hash,
                source_workspace_id=binding.workspace_id,
                organization_id=binding.organization_id,
                expected_data_version_revision=expected_data_version_revision,
                operation_id=operation_id,
            )
            try:
                package.require_company_acceptance(receipt)
            except MigrationFoundationError as error:
                raise MigrationConflictError(
                    "Company capture changed or belongs to another acceptance; reload and review it."
                ) from error
        return package, receipt

    def confirm_unpublished_attempt(
        self, binding: OdooDatabaseBinding, admission: OdooCompanyCaptureAdmission,
        publication_id: str, *, actor: Actor,
    ) -> bool:
        """Only compensate when the CAS is proven not to have promoted the candidate."""
        def check() -> bool:
            owner = self.access.require(actor, Capability.PROTECTED_EVIDENCE_MANAGE, workspace_id=binding.workspace_id)
            if owner.project_id != admission.scope.project_id or owner.data_version_id != admission.scope.data_version_id:
                return False
            current = self.packages.repository.get_source_package(owner.data_version_id)
            if current is None or current.state is not SourcePackageState.DRAFT:
                return False
            if current.revision == admission.package_revision:
                return True
            if current.revision != admission.package_revision + 1:
                # More than one intervening revision cannot establish whether
                # our candidate was once a successfully promoted capture.
                return False
            return not any(
                OdooCompanyCaptureManifest.from_dict(item.manifest.get(COMPANY_CAPTURE_MANIFEST_KEY)).publication_id == publication_id
                for item in current.datasets
            )

        return self._run_local(check)

    def read(self, workspace_id: str, *, actor: Actor) -> OdooSourceCompanyScope | None:
        """Read the exact current choice, not a fresh or dynamically broadened list."""
        def current_package() -> DataVersionSourcePackage | None:
            owner = self.access.require(
                actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=workspace_id,
            )
            package = self.packages.repository.get_source_package(owner.data_version_id)
            if package is not None and (
                package.project_id != owner.project_id
                or package.data_version_id != owner.data_version_id
            ):
                raise MigrationFoundationError("The company choice belongs to another DataVersion.")
            return package

        package = self._run_local(current_package)
        if package is None or package.odoo_company_scope is None:
            return None
        return self.protected.read(
            package.project_id, package.data_version_id, package.odoo_company_scope,
        )
