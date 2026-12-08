"""Accept exact offline company archive bytes as a receiver-owned source only.

One shared company artifact publisher and freeze journal are used. Historical
Odoo identities remain protected provenance, never live database authority.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from typing import Protocol
from uuid import UUID, uuid4, uuid5

from impodo.application.data_version.company_acceptance_receipt import (
    CompanyArchiveSourceAcceptanceReceipt,
)
from impodo.application.data_version.company_archive_coordinator import (
    CompanyArchiveRestoreCoordinator,
    CompanyArchiveRestoreNavigation,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCaptureArtifactPublisher,
)
from impodo.application.data_version.company_projection_admission import (
    ArchiveCompanyProjectionRepository,
    ArchiveProjectionControl,
    read_archive_projection_control,
)
from impodo.application.data_version.company_source_projection import (
    AcceptedArchiveCompanyProjection,
    AcceptedArchiveCompanyProjectionReceipt,
    ArchivedCompanySourceProjection,
    project_company_capture_rows,
)
from impodo.application.data_version.odoo_company_scope import (
    OdooSourceCompanyScopeStore,
)
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    DataVersionSourceRepository,
    SourcePackageDataset,
    SourcePackageOrigin,
    SourcePackageState,
)
from impodo.application.odoo_saved_company_archive import (
    CompanySavedArchiveSourceReader,
    RetainedCompanyArchiveImport,
    RetainedCompanyArchiveMaterial,
)
from impodo.application.shared.artifacts import DataVersionSourceArtifactStore
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.domain.data_version.models import DataVersion, DataVersionState
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_MANIFEST_KEY,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.odoo.company_scoped_capture import (
    OdooCapturedCompanyRecord,
    OdooCompanyScopedCapturePlan,
)
from impodo.domain.odoo.company_source_projection import (
    CompanyContextRecord,
    CompanyLogicalRecord,
)
from impodo.domain.odoo.source_company_scope import (
    CompanyArchiveSourceOrigin,
    OdooSourceCompanyScope,
)
from impodo.domain.odoo_source_capture import (
    CancellationProbe,
    OdooSourceCaptureLimitError,
    require_not_cancelled,
)
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.project.foundation import (
    FaultInjector,
    MigrationConflictError,
    MigrationFoundationError,
    MigrationOperationIntent,
    require_hash,
    require_revision,
    require_uuid,
    utc_now,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Actor, AuthorizationPolicy, Capability


class CompanyArchiveSourceRepository(DataVersionSourceRepository, ArchiveCompanyProjectionRepository, Protocol):
    """Exact receiver ownership, draft publication and the shared freeze ledger."""

    def accepted_company_archive_sources(self, project_id: str) -> dict[str, CompanyArchiveRestoreNavigation]: ...

    def provision_company_archive_source(
        self,
        retained: RetainedCompanyArchiveImport,
        *,
        expected_project_revision: int,
        actor: Actor,
        resume_existing: bool = False,
    ) -> DataVersion: ...

    def provision_archive_restore_coordinator(
        self, acceptance: CompanyArchiveSourceAcceptanceReceipt, *,
        expected_project_revision: int, actor: Actor, fault: FaultInjector | None = None,
        resume_existing: bool = False,
    ) -> CompanyArchiveRestoreCoordinator: ...

    def require_archive_restore_coordinator(
        self, acceptance: CompanyArchiveSourceAcceptanceReceipt,
    ) -> CompanyArchiveRestoreCoordinator: ...

    def require_archive_source_owner(
        self,
        project_id: str,
        data_version_id: str,
        origin: CompanyArchiveSourceOrigin,
    ) -> RetainedCompanyArchiveImport: ...

    def get_data_version(self, data_version_id: str) -> DataVersion: ...

    def get_operation_intent(self, operation_id: str) -> MigrationOperationIntent: ...


@dataclass(frozen=True, slots=True, repr=False)
class _ArchivePublicationRows:
    """One historical model's re-owned publication plan and exact typed values."""

    model: str
    scope_hash: str
    plan_hash: str
    membership_field: str | None
    records: tuple[OdooCapturedCompanyRecord, ...]
    context_row_counts: tuple[int, ...]
    context_digests: tuple[str, ...]
    context_high_water_ids: tuple[int, ...] = field(repr=False)
    schema: CompanyCaptureModelSchema = field(repr=False)

    @property
    def row_count(self) -> int:
        return len(self.records)


class CompanyArchiveSourceAcceptanceService:
    """Publish archive-origin source evidence without an ordinary transfer workspace."""

    def __init__(
        self,
        repository: CompanyArchiveSourceRepository,
        authorization: AuthorizationPolicy,
        reader: CompanySavedArchiveSourceReader,
        protected: OdooSourceCompanyScopeStore,
        artifacts: DataVersionSourceArtifactStore,
        publisher: CompanyCaptureArtifactPublisher,
        verifier: CompanyCaptureEvidenceVerifier,
        *,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self.repository = repository
        self.authorization = authorization
        self.reader = reader
        self.protected = protected
        self.artifacts = artifacts
        self.publisher = publisher
        self.verifier = verifier
        self._run_local = local_operation or direct_local_operation

    def accept(
        self,
        project_id: str,
        import_id: str,
        *,
        actor: Actor,
        expected_import_hash: str,
        expected_project_revision: int,
        cancellation: CancellationProbe | None = None,
        fault: FaultInjector | None = None,
        resume_existing: bool = False,
    ) -> DataVersionSourcePackage:
        """Authenticate all historical models, re-own their bytes, and accept exactly once."""
        project_id = require_uuid(project_id, "project_id")
        require_uuid(import_id, "archive_import_id")
        require_hash(expected_import_hash, "retained_import_hash")
        require_revision(expected_project_revision, "expected_project_revision")
        self._authorize_accept(actor, project_id)
        require_not_cancelled(cancellation)
        publication_id = str(uuid4())
        with ExitStack() as cleanup:
            with self.reader.open_source(
                project_id,
                import_id,
                actor=actor,
                expected_import_hash=expected_import_hash,
                cancellation=cancellation,
            ) as material:
                if (
                    material.retained.project_id,
                    material.retained.import_id,
                    material.retained.content_hash,
                ) != (project_id, import_id, expected_import_hash):
                    raise MigrationConflictError(
                        "Retained company archive authority changed"
                    )
                data, package = self._run_local(
                    lambda: self._provision(
                        material.retained,
                        expected_project_revision,
                        actor,
                        resume_existing=resume_existing,
                    )
                )
                scope = _receiving_scope(material.projection, data)
                package = self._prepare_scope(data, package, scope, actor)
                plans = _receiving_plans(material.projection, scope)
                if not package.datasets:
                    candidate = self._stage_models(
                        package,
                        scope,
                        material,
                        plans,
                        publication_id,
                        cleanup,
                        cancellation,
                    )
                    self.verifier.verify(candidate, scope, cancellation=cancellation)
                    if fault is not None:
                        fault("ARCHIVE_MODEL_SET_STAGED")
                else:
                    candidate = None
                    _require_exact_models(package, material.projection, plans)
                    self.verifier.verify(package, scope, cancellation=cancellation)
            # Receipt rechecked by the reader on normal exit; no archive
            # materialization or artifact I/O occurs inside the local CAS.
            if candidate is not None:
                package = self._promote_models(
                    candidate, package, publication_id, actor, cleanup
                )
                if fault is not None:
                    fault("ARCHIVE_PACKAGE_PUBLISHED")
            require_not_cancelled(cancellation)
            return self._run_local(lambda: self._freeze(package, scope, actor, fault))

    def _authorize_accept(self, actor: Actor, project_id: str) -> None:
        for capability in (
            Capability.PROJECT_VIEW,
            Capability.PROJECT_EDIT,
            Capability.DATA_VERSION_CREATE,
            Capability.DATA_VERSION_EDIT,
            Capability.PROTECTED_EVIDENCE_READ,
            Capability.PROTECTED_EVIDENCE_MANAGE,
        ):
            self.authorization.require(actor, capability, project_id=project_id)

    def _provision(self, retained, expected_project_revision, actor, *, resume_existing: bool = False):
        self._authorize_accept(actor, retained.project_id)
        data = self.repository.provision_company_archive_source(
            retained,
            expected_project_revision=expected_project_revision,
            actor=actor,
            resume_existing=resume_existing,
        )
        if data.project_id != retained.project_id or data.optimistic_revision not in (
            1,
            2,
        ):
            raise MigrationConflictError("The receiving archive DataVersion changed")
        return data, self.repository.get_source_package(data.data_version_id)

    def _prepare_scope(self, data, package, scope, actor) -> DataVersionSourcePackage:
        if package is not None:
            reference = package.odoo_company_scope
            if (
                reference is None
                or self.protected.read(data.project_id, data.data_version_id, reference)
                != scope
            ):
                raise MigrationConflictError(
                    "The receiving archive source choice changed"
                )
            if package.origin is not SourcePackageOrigin.ODOO or package.revision != (
                1
                + int(bool(package.datasets))
                + int(package.state is SourcePackageState.FROZEN)
            ):
                raise MigrationConflictError(
                    "The receiving archive source revision changed"
                )
            return package
        if data.state is not DataVersionState.DRAFT or data.optimistic_revision != 1:
            raise MigrationConflictError(
                "The receiving archive DataVersion is unavailable"
            )
        reference = self.protected.put(scope)
        candidate = DataVersionSourcePackage(
            data_version_id=data.data_version_id,
            project_id=data.project_id,
            revision=1,
            origin=SourcePackageOrigin.ODOO,
            state=SourcePackageState.DRAFT,
            files=(),
            catalogs=(),
            configurations=(),
            datasets=(),
            updated_at=utc_now(),
            odoo_company_scope=reference,
        )

        def publish() -> DataVersionSourcePackage:
            self._authorize_accept(actor, data.project_id)
            return self.repository.replace_draft_source_package(
                candidate,
                expected_package_revision=None,
                actor=actor,
            )

        return self._run_local(publish)

    def _stage_models(
        self,
        package: DataVersionSourcePackage,
        scope: OdooSourceCompanyScope,
        material: RetainedCompanyArchiveMaterial,
        plans: dict[str, OdooCompanyScopedCapturePlan],
        publication_id: str,
        cleanup: ExitStack,
        cancellation: CancellationProbe | None,
    ) -> DataVersionSourcePackage:
        policy = odoo_source_policy(scope.choice.selected.odoo_major)
        if policy is None:
            raise MigrationFoundationError(
                "Company archive source policy is unavailable"
            )
        remaining = policy.max_project_history_bytes - self.publisher.retained_bytes(
            scope.project_id, scope.data_version_id
        )
        if remaining <= 0:
            raise OdooSourceCaptureLimitError(
                "Company capture history quota would be exceeded"
            )
        self.artifacts.ensure_source_snapshot_capacity(
            scope.data_version_id,
            required_bytes=min(remaining, len(plans) * policy.max_snapshot_bytes)
            + policy.max_temporary_bytes,
        )
        plan_hashes = tuple(sorted(plan.content_hash for plan in plans.values()))
        datasets: list[SourcePackageDataset] = []
        for historical, records in material.models:
            require_not_cancelled(cancellation)
            if remaining <= 0:
                raise OdooSourceCaptureLimitError(
                    "Company capture history quota would be exceeded"
                )
            plan = plans[historical.manifest.model]
            result = _publication_rows(scope, plan, historical, records, cancellation)
            dataset, size = self.publisher.publish_model(
                scope.project_id,
                publication_id,
                plan,
                result,
                plan_hashes,
                policy=policy,
                maximum_bytes=min(remaining, policy.max_snapshot_bytes),
                cleanup=cleanup,
                cancellation=cancellation,
            )
            datasets.append(dataset)
            remaining -= size
            del result, records
        candidate = replace(
            package,
            revision=package.revision + 1,
            datasets=tuple(datasets),
            updated_at=utc_now(),
        )
        _require_exact_models(candidate, material.projection, plans)
        if (
            self.publisher.retained_bytes(scope.project_id, scope.data_version_id)
            > policy.max_project_history_bytes
        ):
            raise OdooSourceCaptureLimitError(
                "Company capture history quota would be exceeded"
            )
        return candidate

    def _promote_models(self, candidate, package, publication_id, actor, cleanup):
        def promote() -> DataVersionSourcePackage:
            self._authorize_accept(actor, package.project_id)
            return self.repository.replace_draft_source_package(
                candidate,
                expected_package_revision=package.revision,
                actor=actor,
            )

        try:
            saved = self._run_local(promote)
        except BaseException:
            # A lost or unverifiable CAS reply must not discard published bytes.
            absent = False
            try:
                current = self._run_local(
                    lambda: self.repository.get_source_package(package.data_version_id)
                )
                if current is not None:
                    absent = current == package or (
                        current.state is SourcePackageState.DRAFT
                        and current.revision == package.revision + 1
                        and not any(
                            _manifest(dataset).publication_id == publication_id
                            for dataset in current.datasets
                        )
                    )
            finally:
                if not absent:
                    cleanup.pop_all()
            raise
        cleanup.pop_all()
        return saved

    def _freeze(self, package, scope, actor, fault) -> DataVersionSourcePackage:
        self._authorize_accept(actor, package.project_id)
        current = self.repository.get_source_package(package.data_version_id)
        if current != package or scope.archive_origin is None:
            raise MigrationConflictError(
                "The receiving archive source changed before acceptance"
            )
        receipt = CompanyArchiveSourceAcceptanceReceipt(
            package.project_id,
            package.data_version_id,
            package.revision - int(package.state is SourcePackageState.FROZEN),
            package.content_hash,
            scope.content_hash,
            scope.archive_origin,
            1,
            str(uuid5(UUID(scope.archive_origin.import_id), "accept-archive-source")),
        )
        package.require_archive_company_acceptance(receipt)
        return self.repository.freeze_company_source_package(
            package.data_version_id,
            receipt=receipt,
            expected_data_version_revision=receipt.expected_data_version_revision,
            expected_package_revision=receipt.package_revision,
            operation_id=receipt.operation_id,
            request_hash=receipt.request_hash,
            actor=actor,
            fault=fault,
        )

    def project_restore_sources(
        self, project_id: str, *, actor: Actor,
    ) -> dict[str, CompanyArchiveRestoreNavigation]:
        """Authorize a compact navigation-only list of receiving archive sources."""
        project_id = require_uuid(project_id, "project_id")
        for capability in (Capability.PROJECT_VIEW, Capability.PROTECTED_EVIDENCE_READ):
            self.authorization.require(actor, capability, project_id=project_id)
        return self._run_local(lambda: self.repository.accepted_company_archive_sources(project_id))

    def prepare_restore_coordinator(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str, expected_project_revision: int,
        fault: FaultInjector | None = None,
        resume_existing: bool = False,
    ) -> CompanyArchiveRestoreCoordinator:
        """Prepare only an exact receiver-owned local coordinator; no Odoo calls."""
        project_id = require_uuid(project_id, "project_id")
        data_version_id = require_uuid(data_version_id, "data_version_id")
        require_hash(expected_acceptance_request_hash, "archive_acceptance_request_hash")
        require_revision(expected_project_revision, "project_revision")
        for capability in (
            Capability.PROJECT_EDIT,
            Capability.MIGRATION_RUN_CREATE,
            Capability.MIGRATION_WORKSPACE_CREATE,
        ):
            self.authorization.require(actor, capability, project_id=project_id)
        read = lambda: self._read_control(
            project_id, data_version_id, expected_acceptance_request_hash, actor,
        )
        control = self._run_local(read)
        reference = control.package.odoo_company_scope
        if reference is None:
            raise MigrationConflictError("Accepted company archive scope is missing")
        scope = self.protected.read(project_id, data_version_id, reference)
        if scope.archive_origin != control.receipt.archive_origin or scope.content_hash != control.receipt.scope_hash:
            raise MigrationConflictError("The accepted company archive scope changed")

        def provision() -> CompanyArchiveRestoreCoordinator:
            for capability in (
                Capability.PROJECT_EDIT,
                Capability.MIGRATION_RUN_CREATE,
                Capability.MIGRATION_WORKSPACE_CREATE,
            ):
                self.authorization.require(actor, capability, project_id=project_id)
            return self.repository.provision_archive_restore_coordinator(
                control.receipt, expected_project_revision=expected_project_revision,
                actor=actor, fault=fault, resume_existing=resume_existing,
            )

        return self._run_local(provision)

    def reopen_restore_coordinator(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str,
    ) -> CompanyArchiveRestoreCoordinator:
        """Read committed local coordinator authority, never a writer or credential."""
        project_id = require_uuid(project_id, "project_id")
        data_version_id = require_uuid(data_version_id, "data_version_id")
        require_hash(expected_acceptance_request_hash, "archive_acceptance_request_hash")

        def read() -> CompanyArchiveRestoreCoordinator:
            control = read_archive_projection_control(
                self.repository, self.authorization, project_id, data_version_id,
                expected_acceptance_request_hash, actor, require_coordinator=True,
            )
            if control.coordinator is None:
                raise MigrationConflictError("Archive restore coordinator is unavailable")
            return control.coordinator

        return self._run_local(read)

    def scan(
        self,
        project_id: str,
        data_version_id: str,
        *,
        actor: Actor,
        expected_acceptance_request_hash: str,
        consume_logical: Callable[[CompanyLogicalRecord], None] | None = None,
        consume_context: Callable[[CompanyContextRecord, int], None] | None = None,
        cancellation: CancellationProbe | None = None,
    ) -> AcceptedArchiveCompanyProjection:
        """Project an accepted receiver source and re-fence exact local ownership."""
        project_id = require_uuid(project_id, "project_id")
        data_version_id = require_uuid(data_version_id, "data_version_id")
        require_hash(
            expected_acceptance_request_hash, "archive_acceptance_request_hash"
        )
        if consume_logical is None and consume_context is None:
            raise MigrationFoundationError(
                "Choose a company archive projection consumer"
            )
        require_not_cancelled(cancellation)
        read = lambda: self._read_control(
            project_id, data_version_id, expected_acceptance_request_hash, actor
        )
        control = self._run_local(read)
        reference = control.package.odoo_company_scope
        if reference is None:
            raise MigrationConflictError("Accepted company archive scope is missing")
        scope = self.protected.read(project_id, data_version_id, reference)
        projected = project_company_capture_rows(
            control.package,
            scope,
            self.verifier,
            consume_logical=consume_logical,
            consume_context=consume_context,
            cancellation=cancellation,
        )
        require_not_cancelled(cancellation)
        if self._run_local(read) != control:
            raise MigrationConflictError(
                "Accepted company archive changed during projection"
            )
        require_not_cancelled(cancellation)
        return AcceptedArchiveCompanyProjection(
            AcceptedArchiveCompanyProjectionReceipt(
                control.receipt, projected.summaries
            ),
            control.data,
            projected.models,
            projected.verified_models,
            control.package,
        )

    def _read_control(
        self, project_id, data_version_id, request_hash, actor,
    ) -> ArchiveProjectionControl:
        return read_archive_projection_control(
            self.repository, self.authorization, project_id, data_version_id, request_hash, actor,
        )


def _receiving_scope(
    projection: ArchivedCompanySourceProjection, data: DataVersion
) -> OdooSourceCompanyScope:
    if (
        not projection.models
        or projection.receipt.receiving_project_id != data.project_id
    ):
        raise MigrationConflictError(
            "The retained archive source does not match the receiving Project"
        )
    historical = projection.models[0]
    receipt = projection.receipt
    origin = CompanyArchiveSourceOrigin(
        receipt.archive_import_id,
        receipt.retained_import_hash,
        receipt.historical_projection_hash,
        historical.scope.content_hash,
        historical.source_package_hash,
    )
    return replace(
        historical.scope,
        project_id=data.project_id,
        data_version_id=data.data_version_id,
        archive_origin=origin,
    )


def _receiving_plans(
    projection: ArchivedCompanySourceProjection, scope: OdooSourceCompanyScope
) -> dict[str, OdooCompanyScopedCapturePlan]:
    plans = {}
    for verified in projection.verified_models:
        plan = replace(
            verified.manifest.reconstruct_plan(verified.source_binding),
            data_version_id=scope.data_version_id,
            scope_hash=scope.content_hash,
            package_revision=1,
        )
        plan.require_scope(scope)
        plans[plan.spec.model] = plan
    return plans


def _manifest(dataset: SourcePackageDataset) -> OdooCompanyCaptureManifest:
    return OdooCompanyCaptureManifest.from_dict(
        dataset.manifest.get(COMPANY_CAPTURE_MANIFEST_KEY)
    )


def _require_exact_models(package, projection, plans) -> None:
    historical = {
        model.manifest.model: model.manifest for model in projection.verified_models
    }
    actual = {manifest.model: manifest for manifest in map(_manifest, package.datasets)}
    if set(actual) != set(historical) or set(actual) != set(plans):
        raise MigrationConflictError(
            "The receiving archive model set differs from the retained archive"
        )
    for model, manifest in actual.items():
        old = historical[model]
        if (
            manifest.plan_hash != plans[model].content_hash
            or manifest.row_count != old.row_count
            or manifest.context_hashes != old.context_hashes
            or manifest.context_row_counts != old.context_row_counts
            or manifest.context_digests != old.context_digests
            or manifest.context_high_water_hash != old.context_high_water_hash
        ):
            raise MigrationConflictError(
                "The receiving archive model evidence differs from the retained archive"
            )


def _publication_rows(
    scope, plan, historical, records, cancellation
) -> _ArchivePublicationRows:
    manifest = historical.manifest
    company_positions = {
        company: offset
        for offset, company in enumerate(
            scope.choice.selected.context.allowed_company_ids, 1
        )
    }
    high_water = [0] * len(plan.contexts)
    for record in records:
        require_not_cancelled(cancellation)
        high_water[0] = record.record_id
        for observation in record.observations:
            high_water[company_positions[observation.company_id]] = record.record_id
    if content_hash(tuple(high_water)) != manifest.context_high_water_hash:
        raise MigrationFoundationError(
            "Historical archive context high-water evidence changed"
        )
    return _ArchivePublicationRows(
        manifest.model,
        plan.scope_hash,
        plan.content_hash,
        manifest.membership_field,
        records,
        manifest.context_row_counts,
        manifest.context_digests,
        tuple(high_water),
        historical.schema,
    )
