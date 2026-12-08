"""Retain and reopen actual accepted company scopes using shared projection.

The registry pins existing protected DataVersion artifacts. This service has
no source connector, credential service, or ordinary singleton transfer path.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from typing import Protocol
from uuid import UUID, uuid5

from impodo.application.data_version.company_acceptance_receipt import (
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjection,
    CompanySourceProjectionService,
)
from impodo.application.odoo_saved_archive_use import (
    ReadHolderAuthority,
    hold_saved_read,
)
from impodo.application.odoo_saved_company_data_comparison import (
    CompanySavedComparisonAccumulator,
    CompanySavedVersionComparison,
)
from impodo.application.shared.artifacts import ArtifactStoreError
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.shared.secrets import SecretStoreError
from impodo.application.workspace.access import (
    WorkspaceAccessContext,
    WorkspaceAccessService,
    bind_workspace_access_context,
)
from impodo.domain.data_version.models import DataVersion, DataVersionState
from impodo.domain.odoo.company_source_projection import CompanyLogicalRecord
from impodo.domain.odoo_saved_company_data import (
    SavedOdooCompanyConfiguration,
    SavedOdooCompanyDataVersion,
)
from impodo.domain.odoo_saved_data import SavedOdooDataDefinition
from impodo.domain.odoo_saved_data_retention import (
    SavedOdooReadHolder,
    SavedOdooVersionRetiredError,
    SavedOdooVersionUse,
    SavedOdooVersionUseKind,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
    MigrationOperationReplayError,
    require_hash,
    require_revision,
    require_uuid,
    required_text,
    utc_now,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import (
    Actor,
    ActorIdentity,
    AuthorizationError,
    Capability,
)
from impodo.domain.workspace.errors import WorkspaceError


class SavedOdooCompanyRepository(Protocol):
    """The explicit group-only branch of the shared saved registry."""

    def retain_company_capture(
        self,
        definition: SavedOdooDataDefinition,
        version: SavedOdooCompanyDataVersion,
        acceptance: CompanySourceAcceptanceReceipt,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]: ...

    def get_company_version_for_operation(
        self, project_id: str, saved_data_id: str, operation_id: str
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion] | None: ...

    def get_company_version(
        self,
        project_id: str,
        saved_data_id: str,
        version_number: int,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]: ...

    def get_latest_company_version(
        self,
        project_id: str,
        saved_data_id: str,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]: ...

    def append_company_capture(
        self,
        configuration: SavedOdooCompanyConfiguration,
        version: SavedOdooCompanyDataVersion,
        acceptance: CompanySourceAcceptanceReceipt,
        *,
        expected_revision: int,
        expected_latest_version_hash: str,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]: ...

    def acquire_version_uses(
        self,
        versions: tuple[SavedOdooCompanyDataVersion, ...],
        *,
        kind: SavedOdooVersionUseKind,
        actor: ActorIdentity,
        read_holder: SavedOdooReadHolder | None = None,
    ) -> tuple[SavedOdooVersionUse, ...]: ...

    def release_version_uses(
        self,
        claims: tuple[SavedOdooVersionUse, ...],
        *,
        actor: ActorIdentity,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class RetainedCompanyCapture:
    """Authenticated read-only group evidence, never destination write authority."""

    definition: SavedOdooDataDefinition
    version: SavedOdooCompanyDataVersion
    projection: CompanySourceProjection


type _RetainedAdmission = tuple[
    SavedOdooDataDefinition,
    SavedOdooCompanyDataVersion,
    WorkspaceAccessContext,
]


@dataclass(frozen=True, slots=True)
class _RetentionRequest:
    workspace_id: str
    label: str
    operation_id: str
    acceptance_request_hash: str
    data_version_revision: int

    @property
    def saved_data_id(self) -> str:
        return str(uuid5(UUID(self.operation_id), "saved-company-data"))

    def fingerprint(self, actor: Actor, owner: WorkspaceAccessContext) -> str:
        return content_hash(
            {
                "kind": "RETAIN_COMPANY_CAPTURE",
                "request": asdict(self),
                "project_id": owner.project_id,
                "data_version_id": owner.data_version_id,
                "actor": {
                    "issuer": actor.identity.issuer,
                    "subject_id": actor.identity.subject_id,
                },
            }
        )


@dataclass(frozen=True, slots=True)
class _RefreshRequest:
    project_id: str
    saved_data_id: str
    workspace_id: str
    operation_id: str
    acceptance_request_hash: str
    data_version_revision: int
    expected_revision: int
    expected_latest_version_hash: str

    def fingerprint(self, actor: Actor, owner: WorkspaceAccessContext) -> str:
        return content_hash(
            {
                "kind": "REFRESH_COMPANY_CAPTURE",
                "request": asdict(self),
                "data_version_id": owner.data_version_id,
                "actor": {
                    "issuer": actor.identity.issuer,
                    "subject_id": actor.identity.subject_id,
                },
            }
        )


class OdooSavedCompanyDataService:
    """Pin and reopen the exact accepted source, with no new Odoo calls."""

    def __init__(
        self,
        repository: SavedOdooCompanyRepository,
        access: WorkspaceAccessService,
        projection: CompanySourceProjectionService,
        *,
        local_operation: LocalOperation | None = None,
        read_holder_authority: ReadHolderAuthority | None = None,
    ) -> None:
        self.repository = repository
        self.access = access
        self.projection = projection
        self._run_local = local_operation or direct_local_operation
        self.read_holder_authority = read_holder_authority

    def retain(
        self,
        source_workspace_id: str,
        *,
        actor: Actor,
        label: str,
        operation_id: str,
        expected_acceptance_request_hash: str,
        expected_data_version_revision: int,
        cancellation: CancellationProbe | None = None,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]:
        """Retain a complete accepted group once for the exact authorized request."""

        request = _RetentionRequest(
            require_uuid(source_workspace_id, "workspace_id"),
            required_text(label, "label", maximum=300),
            require_uuid(operation_id, "operation_id"),
            require_hash(expected_acceptance_request_hash, "acceptance_request_hash"),
            require_revision(expected_data_version_revision, "data_version_revision"),
        )
        require_not_cancelled(cancellation)
        owner, replay = self._run_local(lambda: self._admit_retention(request, actor))
        if replay is not None:
            return replay
        projection = self.projection.scan(
            request.workspace_id,
            actor=actor,
            consume_logical=lambda _: None,
            cancellation=cancellation,
            expected_acceptance_request_hash=request.acceptance_request_hash,
            expected_data_version_revision=request.data_version_revision,
        )
        acceptance = projection.receipt.acceptance
        data = projection.data_version
        self._require_request(request, owner, data, acceptance)
        configuration = self._configuration(
            projection, request.fingerprint(actor, owner)
        )
        now = utc_now()
        choice = projection.models[0].scope.choice.selected
        definition = SavedOdooDataDefinition(
            saved_data_id=request.saved_data_id,
            project_id=data.project_id,
            label=request.label,
            revision=1,
            source_workspace_id=request.workspace_id,
            source_target_hash=choice.identity.target_hash,
            source_company_hash=configuration.company_set_hash,
            odoo_major=choice.odoo_major,
            config_json=configuration.encode(),
            latest_version=None,
            created_at=now,
            updated_at=now,
        )
        version = self._version(
            projection,
            data,
            definition,
            request.operation_id,
            operation_request_hash=configuration.retention_request_hash,
            version_number=1,
            previous_version_hash=None,
        )
        require_not_cancelled(cancellation)

        def publish() -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]:
            if (
                self._authorized_owner(request.workspace_id, actor, retain=True)
                != owner
            ):
                raise MigrationConflictError(
                    "Accepted company capture changed before retention"
                )
            return self.repository.retain_company_capture(
                definition, version, acceptance
            )

        return self._run_local(publish)

    def refresh(
        self,
        project_id: str,
        saved_data_id: str,
        source_workspace_id: str,
        *,
        actor: Actor,
        expected_revision: int,
        expected_latest_version_hash: str,
        operation_id: str,
        expected_acceptance_request_hash: str,
        expected_data_version_revision: int,
        cancellation: CancellationProbe | None = None,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]:
        """Append one independently accepted complete capture to the saved group.

        This local publication command does not perform live source capture,
        edit the reusable configuration, or grant group restore authority.
        """
        request = _RefreshRequest(
            require_uuid(project_id, "project_id"),
            require_uuid(saved_data_id, "saved_data_id"),
            require_uuid(source_workspace_id, "workspace_id"),
            require_uuid(operation_id, "operation_id"),
            require_hash(expected_acceptance_request_hash, "acceptance_request_hash"),
            require_revision(expected_data_version_revision, "data_version_revision"),
            require_revision(expected_revision, "expected_revision"),
            require_hash(expected_latest_version_hash, "expected_latest_version_hash"),
        )
        require_not_cancelled(cancellation)
        owner, definition, latest, replay = self._run_local(
            lambda: self._admit_refresh(request, actor)
        )
        if replay:
            return definition, latest
        projection = self.projection.scan(
            request.workspace_id,
            actor=actor,
            consume_logical=lambda _: None,
            cancellation=cancellation,
            expected_acceptance_request_hash=request.acceptance_request_hash,
            expected_data_version_revision=request.data_version_revision,
        )
        acceptance, data = projection.receipt.acceptance, projection.data_version
        self._require_request(request, owner, data, acceptance)
        configuration = SavedOdooCompanyConfiguration.from_definition(definition)
        choice = projection.models[0].scope.choice.selected
        if (
            self._configuration(projection, configuration.retention_request_hash)
            != configuration
            or choice.identity.target_hash != definition.source_target_hash
            or choice.odoo_major != definition.odoo_major
        ):
            raise MigrationConflictError(
                "Saved company capture configuration changed; review a fresh saved set"
            )
        version = self._version(
            projection,
            data,
            definition,
            request.operation_id,
            operation_request_hash=request.fingerprint(actor, owner),
            version_number=latest.version_number + 1,
            previous_version_hash=latest.content_hash,
        )
        require_not_cancelled(cancellation)

        def publish() -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]:
            self._require_saved_owner(definition, actor)
            if (
                self._authorized_owner(request.workspace_id, actor, retain=True)
                != owner
            ):
                raise MigrationConflictError(
                    "Accepted company capture changed before refresh"
                )
            return self.repository.append_company_capture(
                configuration,
                version,
                acceptance,
                expected_revision=request.expected_revision,
                expected_latest_version_hash=request.expected_latest_version_hash,
            )

        return self._run_local(publish)

    def _admit_refresh(
        self,
        request: _RefreshRequest,
        actor: Actor,
    ) -> tuple[
        WorkspaceAccessContext,
        SavedOdooDataDefinition,
        SavedOdooCompanyDataVersion,
        bool,
    ]:
        owner = self._authorized_owner(request.workspace_id, actor, retain=True)
        if owner.project_id != request.project_id:
            raise MigrationConflictError(
                "Accepted company capture belongs to another project"
            )
        replay = self.repository.get_company_version_for_operation(
            request.project_id, request.saved_data_id, request.operation_id
        )
        if replay is not None:
            definition, version = replay
            self._require_saved_owner(definition, actor)
            if (
                version.version_number < 2
                or version.operation_request_hash != request.fingerprint(actor, owner)
                or version.version_number != request.expected_revision
                or version.previous_version_hash != request.expected_latest_version_hash
                or version.workspace_id != request.workspace_id
                or version.data_version_id != owner.data_version_id
                or version.data_version_revision != request.data_version_revision
                or version.acceptance_request_hash != request.acceptance_request_hash
            ):
                raise MigrationOperationReplayError(
                    "Saved company refresh operation was reused for different evidence"
                )
            return owner, definition, version, True
        definition, latest = self.repository.get_latest_company_version(
            request.project_id, request.saved_data_id
        )
        self._require_saved_owner(definition, actor)
        if (
            definition.revision != request.expected_revision
            or latest.content_hash != request.expected_latest_version_hash
        ):
            raise MigrationConflictError(
                "Saved company capture changed; review the latest version"
            )
        if (
            request.workspace_id == latest.workspace_id
            or owner.data_version_id == latest.data_version_id
        ):
            raise MigrationConflictError(
                "Refresh requires a newly accepted company capture"
            )
        return owner, definition, latest, False

    def _require_saved_owner(
        self, definition: SavedOdooDataDefinition, actor: Actor
    ) -> None:
        owner = self._authorized_owner(
            definition.source_workspace_id, actor, retain=True
        )
        if owner.project_id != definition.project_id:
            raise MigrationConflictError(
                "Saved company capture changed its project owner"
            )

    def _admit_retention(
        self,
        request: _RetentionRequest,
        actor: Actor,
    ) -> tuple[
        WorkspaceAccessContext,
        tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion] | None,
    ]:
        owner = self._authorized_owner(request.workspace_id, actor, retain=True)
        replay = self.repository.get_company_version_for_operation(
            owner.project_id, request.saved_data_id, request.operation_id
        )
        if replay is not None:
            definition, version = replay
            if (
                SavedOdooCompanyConfiguration.from_definition(
                    definition
                ).retention_request_hash
                != request.fingerprint(actor, owner)
                or version.operation_request_hash != request.fingerprint(actor, owner)
                or version.version_number != 1
                or version.workspace_id != request.workspace_id
                or version.data_version_id != owner.data_version_id
                or version.data_version_revision != request.data_version_revision
                or version.acceptance_request_hash != request.acceptance_request_hash
                or definition.label != request.label
            ):
                raise MigrationOperationReplayError(
                    "Saved company retention operation was reused for different evidence"
                )
        return owner, replay

    def _authorized_owner(
        self, workspace_id: str, actor: Actor, *, retain: bool
    ) -> WorkspaceAccessContext:
        owner = self.access.require(
            actor, Capability.PROJECT_VIEW, workspace_id=workspace_id
        )
        with bind_workspace_access_context(owner):
            self.access.require(
                actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=workspace_id
            )
            if retain:
                self.access.require(
                    actor, Capability.SOURCE_CONFIGURE, workspace_id=workspace_id
                )
                self.access.require(
                    actor, Capability.SOURCE_CAPTURE, workspace_id=workspace_id
                )
        return owner

    @staticmethod
    def _require_request(
        request: _RetentionRequest | _RefreshRequest,
        owner: WorkspaceAccessContext,
        data: DataVersion,
        acceptance: CompanySourceAcceptanceReceipt,
    ) -> None:
        if (
            data.project_id != owner.project_id
            or data.data_version_id != owner.data_version_id
            or acceptance.request_hash != request.acceptance_request_hash
            or acceptance.source_workspace_id != request.workspace_id
            or acceptance.project_id != data.project_id
            or acceptance.data_version_id != data.data_version_id
            or acceptance.package_hash != data.source_package_hash
            or acceptance.expected_data_version_revision + 1
            != request.data_version_revision
            or data.optimistic_revision != request.data_version_revision
        ):
            raise MigrationConflictError(
                "Review the exact accepted company source before saving it"
            )

    @staticmethod
    def _configuration(
        projection: CompanySourceProjection,
        retention_request_hash: str,
    ) -> SavedOdooCompanyConfiguration:
        scope = projection.models[0].scope
        selected = scope.choice.selected
        # Bind capture meaning (not observation time or a DataVersion ID) to
        # the verified database, principal, permissions, ordered companies
        # and hierarchy. Only the digest leaves protected evidence.
        identity = asdict(selected.identity)
        identity.pop("observed_at")
        choice_hash = content_hash(
            {
                "database_scope_hash": scope.choice.database_scope_hash,
                "generation_hash": scope.generation_hash,
                "choice": {**asdict(selected), "identity": identity},
            }
        )
        selections = tuple(
            sorted(
                (
                    model.manifest.model,
                    content_hash(
                        {
                            "selection": asdict(model.manifest.reviewed_selection),
                            "schema_hash": model.schema.content_hash,
                            "scalar_rules": model.manifest.scalar_rules,
                            "relationship_rules": model.manifest.relationship_rules,
                            "membership_field": model.manifest.membership_field,
                        }
                    ),
                )
                for model in projection.verified_models
            )
        )
        return SavedOdooCompanyConfiguration(
            company_count=len(selected.context.allowed_company_ids),
            company_set_hash=choice_hash,
            model_selection_hashes=selections,
            retention_request_hash=retention_request_hash,
        )

    @staticmethod
    def _version(
        projection: CompanySourceProjection,
        data: DataVersion,
        definition: SavedOdooDataDefinition,
        operation_id: str,
        *,
        operation_request_hash: str,
        version_number: int,
        previous_version_hash: str | None,
    ) -> SavedOdooCompanyDataVersion:
        receipt = projection.receipt
        acceptance = receipt.acceptance
        counts = {model.dataset_id: model.logical_row_count for model in receipt.models}
        manifest_hashes = tuple(
            sorted(
                (model.manifest.model, content_hash(model.manifest.to_dict()))
                for model in projection.models
            )
        )
        row_counts = tuple(
            sorted(
                (model.manifest.model, counts[model.manifest.dataset_id])
                for model in projection.models
            )
        )
        if data.frozen_at is None:
            raise MigrationConflictError("Accepted company capture has no freeze time")
        return SavedOdooCompanyDataVersion(
            saved_data_id=definition.saved_data_id,
            project_id=definition.project_id,
            version_number=version_number,
            configuration_revision=definition.configuration_revision,
            workspace_id=acceptance.source_workspace_id,
            data_version_id=data.data_version_id,
            data_version_revision=data.optimistic_revision,
            acceptance_request_hash=acceptance.request_hash,
            source_package_hash=acceptance.package_hash,
            source_scope_hash=acceptance.scope_hash,
            projection_hash=receipt.content_hash,
            manifest_hashes=manifest_hashes,
            row_counts=row_counts,
            captured_at=data.frozen_at,
            operation_id=operation_id,
            operation_request_hash=operation_request_hash,
            previous_version_hash=previous_version_hash,
        )

    def reopen(
        self,
        project_id: str,
        saved_data_id: str,
        version_number: int,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> RetainedCompanyCapture:
        """Authorize, reopen and reverify the pinned group before exposing metadata."""

        def admit() -> _RetainedAdmission:
            return self._admit_version(project_id, saved_data_id, version_number, actor)

        require_not_cancelled(cancellation)
        admitted = self._run_local(admit)
        retained = self._verify_retained(admitted, actor, lambda _: None, cancellation)
        require_not_cancelled(cancellation)
        if self._run_local(admit) != admitted:
            raise MigrationConflictError(
                "Retained company capture changed while reopening"
            )
        return retained

    def _admit_version(
        self,
        project_id: str,
        saved_data_id: str,
        version_number: int,
        actor: Actor,
    ) -> _RetainedAdmission:
        self.access.authorization.require(
            actor, Capability.PROJECT_VIEW, project_id=project_id
        )
        definition, version = self.repository.get_company_version(
            project_id, saved_data_id, version_number
        )
        owner = self._authorized_owner(version.workspace_id, actor, retain=False)
        if (
            owner.project_id != project_id
            or owner.data_version_id != version.data_version_id
        ):
            raise MigrationConflictError(
                "Retained company source does not match its DataVersion"
            )
        return definition, version, owner

    def _verify_retained(
        self,
        admitted: _RetainedAdmission,
        actor: Actor,
        consume_logical: Callable[[CompanyLogicalRecord], None],
        cancellation: CancellationProbe | None,
    ) -> RetainedCompanyCapture:
        """Scan once; the consumer must keep disposable candidate state only."""
        definition, version, owner = admitted
        projection = self.projection.scan(
            version.workspace_id,
            actor=actor,
            consume_logical=consume_logical,
            cancellation=cancellation,
            expected_acceptance_request_hash=version.acceptance_request_hash,
            expected_data_version_revision=version.data_version_revision,
        )
        data = projection.data_version
        if (
            data.project_id != owner.project_id
            or data.data_version_id != owner.data_version_id
        ):
            raise MigrationConflictError(
                "Retained company source changed its DataVersion"
            )
        require_retained_company_projection(definition, version, projection)
        require_not_cancelled(cancellation)
        return RetainedCompanyCapture(definition, version, projection)

    @contextmanager
    def archive_read(
        self,
        project_id: str,
        saved_data_id: str,
        version_number: int,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
        read_holder_authority: ReadHolderAuthority | None = None,
    ) -> Iterator[RetainedCompanyCapture]:
        """Hold one exact group archive claim across authenticated artifact reading."""
        project_id = require_uuid(project_id, "project_id")
        saved_data_id = require_uuid(saved_data_id, "saved_data_id")
        version_number = require_revision(version_number, "version_number")

        def admit() -> _RetainedAdmission:
            return self._admit_version(project_id, saved_data_id, version_number, actor)

        def claim(stack: ExitStack):
            admission = admit()
            read_holder = stack.enter_context(hold_saved_read(read_holder_authority))
            return admission, self.repository.acquire_version_uses(
                (admission[1],),
                kind=SavedOdooVersionUseKind.ARCHIVE,
                actor=actor.identity,
                read_holder=read_holder,
            )

        require_not_cancelled(cancellation)
        with ExitStack() as stack:
            admitted, claims = self._run_local(lambda: claim(stack))
            try:
                retained = self._verify_retained(
                    admitted, actor, lambda _: None, cancellation
                )
                if self._run_local(admit) != admitted:
                    raise MigrationConflictError(
                        "Retained company capture changed before export"
                    )
                require_not_cancelled(cancellation)
                yield retained
            finally:
                self._run_local(
                    lambda: self.repository.release_version_uses(
                        claims,
                        actor=actor.identity,
                    )
                )

    def compare_previous(
        self,
        project_id: str,
        saved_data_id: str,
        version_number: int,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> CompanySavedVersionComparison:
        """Compare adjacent immutable group captures without source access.

        Atomically claim both retained reads before materializing any artifact.
        Neither the logical totals nor overlapping context counts grant source
        or destination transport authority.
        """
        project_id = require_uuid(project_id, "project_id")
        saved_data_id = require_uuid(saved_data_id, "saved_data_id")
        version_number = require_revision(version_number, "version_number")

        def admit() -> tuple[_RetainedAdmission | None, _RetainedAdmission]:
            current = self._admit_version(
                project_id, saved_data_id, version_number, actor
            )
            if version_number == 1:
                return None, current
            previous = self._admit_version(
                project_id, saved_data_id, version_number - 1, actor
            )
            if (
                previous[0] != current[0]
                or previous[1].configuration_revision
                != current[1].configuration_revision
                or previous[1].content_hash != current[1].previous_version_hash
            ):
                raise MigrationConflictError(
                    "Company saved capture configuration or predecessor changed"
                )
            return previous, current

        def admit_and_claim(stack: ExitStack) -> tuple[
            _RetainedAdmission | None,
            _RetainedAdmission,
            tuple[SavedOdooVersionUse, ...],
        ]:
            previous, current = admit()
            if previous is None:
                return previous, current, ()
            holder = stack.enter_context(hold_saved_read(self.read_holder_authority))
            # Reuse the same bounded registry owner for authorization, the
            # historical pair and atomic write-claim admission. Repository
            # transactions remain independent and close before either scan.
            return (
                previous,
                current,
                self.repository.acquire_version_uses(
                    (previous[1], current[1]),
                    kind=SavedOdooVersionUseKind.COMPARISON,
                    actor=actor.identity,
                    read_holder=holder,
                ),
            )

        require_not_cancelled(cancellation)
        claims: tuple[SavedOdooVersionUse, ...] = ()
        stack = ExitStack()
        try:
            previous, current, claims = self._run_local(lambda: admit_and_claim(stack))
            if previous is None:
                return CompanySavedVersionComparison(
                    0, 1, unavailable="There is no previous saved version."
                )
            accumulator = CompanySavedComparisonAccumulator()
            older = self._verify_retained(
                previous, actor, accumulator.retain_previous, cancellation
            )
            accumulator.bind_previous(older.projection)
            newer = self._verify_retained(
                current, actor, accumulator.compare_current, cancellation
            )
            models = accumulator.finish(
                older.projection, newer.projection, cancellation=cancellation
            )
            require_not_cancelled(cancellation)

            def recheck_and_release() -> None:
                if admit() != (previous, current):
                    raise MigrationConflictError(
                        "Retained company captures changed while comparing"
                    )
                self.repository.release_version_uses(claims, actor=actor.identity)

            # After both scans have closed, share the final local database
            # owner for re-admission and release. Failed re-admission still
            # releases the pair through the finally block below.
            self._run_local(recheck_and_release)
            claims = ()
            return CompanySavedVersionComparison(
                version_number - 1, version_number, models
            )
        except (MigrationNotFoundError, SavedOdooVersionRetiredError):
            return CompanySavedVersionComparison(
                version_number - 1,
                version_number,
                unavailable="The exact adjacent saved company versions are not both available.",
            )
        except AuthorizationError:
            raise
        except (
            ArtifactStoreError,
            SecretStoreError,
            WorkspaceError,
            ValueError,
            OSError,
        ):
            return CompanySavedVersionComparison(
                version_number - 1,
                version_number,
                unavailable="The complete saved company evidence could not be verified. Check the retained captures and their reviewed configuration.",
            )
        finally:
            try:
                if claims:
                    self._run_local(
                        lambda: self.repository.release_version_uses(
                            claims, actor=actor.identity
                        )
                    )
            finally:
                stack.close()


def require_retained_company_projection(
    definition: SavedOdooDataDefinition,
    version: SavedOdooCompanyDataVersion,
    projection: CompanySourceProjection,
) -> None:
    """Validate capture meaning and exact retained version after a full scan.

    This pure check also admits a verified offline candidate for inspection;
    no imported receipt establishes current database authority or local ownership.
    """
    version.require_definition(definition)
    configuration = SavedOdooCompanyConfiguration.from_definition(definition)
    data, acceptance = projection.data_version, projection.receipt.acceptance
    if (
        data.state is not DataVersionState.FROZEN
        or data.project_id != version.project_id
        or data.data_version_id != version.data_version_id
        or data.source_package_hash != acceptance.package_hash
        or data.optimistic_revision != acceptance.expected_data_version_revision + 1
        or OdooSavedCompanyDataService._configuration(
            projection, configuration.retention_request_hash
        )
        != configuration
        or projection.models[0].scope.choice.selected.identity.target_hash
        != definition.source_target_hash
        or projection.models[0].scope.choice.selected.odoo_major
        != definition.odoo_major
        or OdooSavedCompanyDataService._version(
            projection,
            data,
            definition,
            version.operation_id,
            operation_request_hash=version.operation_request_hash,
            version_number=version.version_number,
            previous_version_hash=version.previous_version_hash,
        )
        != version
    ):
        raise MigrationConflictError(
            "Retained company evidence no longer matches its saved version"
        )
