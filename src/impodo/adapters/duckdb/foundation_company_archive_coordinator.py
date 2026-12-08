"""Create a journal-owned archive group coordinator, never a live SOURCE binding."""

from __future__ import annotations

from datetime import datetime

from impodo.application.data_version.company_acceptance_receipt import (
    CompanyArchiveSourceAcceptanceReceipt,
)
from impodo.application.data_version.company_archive_coordinator import (
    CompanyArchiveRestoreCoordinator,
    CompanyArchiveRestoreNavigation,
)
from impodo.application.odoo_saved_company_archive import RetainedCompanyArchiveImport
from impodo.domain.odoo.source_company_scope import CompanyArchiveSourceOrigin
from impodo.domain.project.foundation import (
    FaultInjector,
    MigrationConflictError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
    require_revision,
    require_uuid,
    utc_now,
)
from impodo.domain.run.models import (
    MigrationRun,
    MigrationRunPurpose,
    MigrationRunState,
)
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.models import MigrationWorkspace, MigrationWorkspaceState

from .foundation_company_archive_child_roots import require_archive_child_roots
from .foundation_repository_mixin import FoundationRepositoryMixin
from .project_evidence_fences import (
    fence_project_evidence_mutation,
    require_no_pending_project_deletion,
)

_KIND = MigrationOperationKind.COMPANY_ARCHIVE_RESTORE_COORDINATOR
_PENDING = "ARCHIVE_COORDINATOR_ROOTS_RESERVED"
_COMMITTED = "ARCHIVE_COORDINATOR_LINKED"


class FoundationCompanyArchiveCoordinator(FoundationRepositoryMixin):
    """Reserve the isolated local restore roots once, without ordinary admission."""

    def accepted_company_archive_sources(self, project_id: str) -> dict[str, CompanyArchiveRestoreNavigation]:
        """One navigation-only registry read; no DataVersion/Workspace store per row."""
        project_id = require_uuid(project_id, "project_id")
        with self.database.connect(self.registry_path) as connection:
            rows = self._rows(connection, """
                SELECT i.*, d.source_package_hash AS current_package_hash,
                       d.optimistic_revision AS current_data_revision,
                       d.frozen_at AS current_frozen_at
                  FROM project_operation_intent i
                  LEFT JOIN data_version d ON d.data_version_id = i.owner_id
                                           AND d.project_id = i.project_id AND d.state = 'FROZEN'
                 WHERE i.project_id = ? AND (
                     (i.owner_kind = 'DATA_VERSION' AND i.kind = 'DATA_VERSION_FREEZE'
                      AND i.state = 'COMMITTED' AND i.stage = 'SOURCE_PACKAGE_FROZEN'
                      AND i.last_error = '' AND d.data_version_id IS NOT NULL
                      AND json_extract_string(i.detail_json, '$.company_acceptance.origin') = 'ENCRYPTED_ARCHIVE')
                     OR (i.kind = 'COMPANY_ARCHIVE_RESTORE_COORDINATOR' AND i.owner_kind = 'MIGRATION_RUN')
                 )
            """, [project_id])
        accepted = {}
        coordinators = {}
        for row in rows:
            intent = self._intent_from_row(row)
            if intent.kind is MigrationOperationKind.DATA_VERSION_FREEZE:
                receipt = CompanyArchiveSourceAcceptanceReceipt.from_dict(intent.detail.get("company_acceptance"))
                if (
                    receipt.project_id != project_id
                    or receipt.package_hash != row["current_package_hash"]
                    or receipt.expected_data_version_revision + 1 != row["current_data_revision"]
                    or receipt.require_intent(intent) != datetime.fromisoformat(str(row["current_frozen_at"]))
                    or receipt.data_version_id in accepted
                ):
                    raise MigrationConflictError("Archive source navigation evidence changed")
                accepted[receipt.data_version_id] = receipt
            else:
                candidate = CompanyArchiveRestoreCoordinator.from_dict(intent.detail.get("coordinator"))
                coordinator = self._decode_archive_coordinator(intent, project_id, candidate.acceptance.data_version_id)
                if coordinator.acceptance.data_version_id in coordinators:
                    raise MigrationConflictError("Archive restore coordinator navigation is duplicated")
                coordinators[coordinator.acceptance.data_version_id] = (coordinator, intent.state)
        result = {}
        for data_version_id, receipt in accepted.items():
            owned = coordinators.get(data_version_id)
            if owned is not None and owned[0].acceptance != receipt:
                raise MigrationConflictError("Archive restore navigation source changed")
            result[data_version_id] = CompanyArchiveRestoreNavigation(
                data_version_id, receipt.request_hash, owned[1].value if owned is not None else None,
            )
        return result

    def provision_archive_restore_coordinator(
        self, acceptance: CompanyArchiveSourceAcceptanceReceipt, *,
        expected_project_revision: int, actor: Actor,
        fault: FaultInjector | None = None,
        resume_existing: bool = False,
    ) -> CompanyArchiveRestoreCoordinator:
        """Bind both roots atomically, then recover the standard workspace store."""
        expected_project_revision = require_revision(expected_project_revision, "project_revision")
        project_id = acceptance.project_id
        data_version_id = acceptance.data_version_id
        operation_id = CompanyArchiveRestoreCoordinator.identity(data_version_id, "operation")
        with self._registry_transactions.transaction() as connection:
            require_no_pending_project_deletion(connection, project_id)
            fence_project_evidence_mutation(connection, project_id)
            self._require_archive_source_owner_in_transaction(
                connection, project_id, data_version_id, acceptance.archive_origin,
            )
            self._require_archive_coordinator_acceptance(connection, acceptance)
            current = self._archive_coordinator_intent(connection, data_version_id)
            if current is None:
                self._assert_workspace_revision(connection, project_id, expected_project_revision)
                if connection.execute(
                    "SELECT 1 FROM migration_project WHERE project_id = ? AND status IN ('DRAFT', 'ACTIVE')",
                    [project_id],
                ).fetchone() is None:
                    raise MigrationConflictError("Choose an open Project for the archive restore")
                row = connection.execute(
                    "SELECT coalesce(max(run_number), 0) + 1 FROM migration_run WHERE project_id = ?",
                    [project_id],
                ).fetchone()
                if row is None:
                    raise MigrationConflictError("Archive restore run numbering is unavailable")
                coordinator = CompanyArchiveRestoreCoordinator(
                    acceptance, expected_project_revision, int(row[0]), utc_now(),
                )
                intent = self._reserve_intent(
                    operation_id=operation_id,
                    project_id=project_id,
                    owner_kind="MIGRATION_RUN",
                    owner_id=coordinator.migration_run_id,
                    kind=_KIND,
                    request_hash=coordinator.request_hash,
                    expected_revision=expected_project_revision,
                    detail={"coordinator": coordinator.to_dict()},
                    actor=actor,
                    connection=connection,
                )
                workspace = self._insert_archive_coordinator_roots(connection, coordinator, actor)
                self._set_pending_stage(connection, operation_id, _PENDING)
            else:
                intent = current
                coordinator = self._decode_archive_coordinator(intent, project_id, data_version_id)
                if (
                    coordinator.acceptance != acceptance
                    or (not resume_existing and coordinator.expected_project_revision != expected_project_revision)
                    or (intent.actor.issuer, intent.actor.subject_id)
                    != (actor.identity.issuer, actor.identity.subject_id)
                ):
                    raise MigrationOperationReplayError(
                        "The archive restore coordinator was reserved for another request"
                    )
                _, workspace = self._require_archive_coordinator_roots(connection, coordinator)
        if intent.state is MigrationOperationState.COMMITTED:
            self.database.ensure_workspace_store(workspace)
            return coordinator
        if fault is not None:
            fault("REGISTRY_COMMITTED")
        self.database.create_workspace_store(workspace)
        if fault is not None:
            fault("STORE_CREATED")
        with self._registry_transactions.transaction() as connection:
            require_no_pending_project_deletion(connection, project_id)
            current = self._archive_coordinator_intent(connection, data_version_id)
            if current is None or self._decode_archive_coordinator(current, project_id, data_version_id) != coordinator:
                raise MigrationConflictError("Archive restore ownership changed during store creation")
            self._require_archive_source_owner_in_transaction(
                connection, project_id, data_version_id, acceptance.archive_origin,
            )
            if current.state is MigrationOperationState.PENDING:
                self._commit_intent(
                    connection, operation_id, stage=_COMMITTED,
                    result={"coordinator_hash": coordinator.content_hash},
                )
        return coordinator

    def require_archive_restore_coordinator(
        self, acceptance: CompanyArchiveSourceAcceptanceReceipt,
    ) -> CompanyArchiveRestoreCoordinator:
        _, coordinator = self.require_archive_projection_owner(acceptance)
        return coordinator

    def require_archive_projection_owner(
        self, acceptance: CompanyArchiveSourceAcceptanceReceipt,
    ) -> tuple[RetainedCompanyArchiveImport, CompanyArchiveRestoreCoordinator]:
        """Read retained and committed coordinator together, once per local operation."""
        with self.database.connect(self.registry_path) as connection:
            retained, coordinator = self._require_archive_restore_control(connection, acceptance)
            _, workspace = self._archive_coordinator_roots(coordinator)
        self.database.ensure_workspace_store(workspace)
        return retained, coordinator

    def require_archive_restore_coordinator_in_transaction(
        self, connection, acceptance: CompanyArchiveSourceAcceptanceReceipt,
    ) -> CompanyArchiveRestoreCoordinator:
        """Fence the exact archive coordinator in an existing registry mutation."""
        _, coordinator = self._require_archive_restore_control(connection, acceptance)
        return coordinator

    def _require_archive_restore_control(
        self, connection, acceptance: CompanyArchiveSourceAcceptanceReceipt,
    ) -> tuple[RetainedCompanyArchiveImport, CompanyArchiveRestoreCoordinator]:
        retained, coordinator, state = self._archive_source_owner_in_transaction(
            connection, acceptance.project_id, acceptance.data_version_id, acceptance.archive_origin,
        )
        if coordinator is None or state is not MigrationOperationState.COMMITTED:
            raise MigrationConflictError("Complete the archive restore coordinator first")
        if coordinator.acceptance != acceptance:
            raise MigrationConflictError("The archive restore coordinator source changed")
        return retained, coordinator

    def _archive_coordinator_intent(self, connection, data_version_id: str) -> MigrationOperationIntent | None:
        rows = self._rows(
            connection,
            "SELECT * FROM project_operation_intent WHERE operation_id = ?",
            [CompanyArchiveRestoreCoordinator.identity(data_version_id, "operation")],
        )
        return self._intent_from_row(rows[0]) if len(rows) == 1 else None

    @staticmethod
    def _decode_archive_coordinator(
        intent: MigrationOperationIntent, project_id: str, data_version_id: str,
    ) -> CompanyArchiveRestoreCoordinator:
        coordinator = CompanyArchiveRestoreCoordinator.from_dict(intent.detail.get("coordinator"))
        if (
            coordinator.acceptance.project_id != project_id
            or coordinator.acceptance.data_version_id != data_version_id
            or intent.project_id != project_id
            or intent.operation_id != coordinator.operation_id
            or intent.owner_kind != "MIGRATION_RUN"
            or intent.owner_id != coordinator.migration_run_id
            or intent.kind is not _KIND
            or intent.request_hash != coordinator.request_hash
            or intent.expected_revision != coordinator.expected_project_revision
            or canonical_json(intent.detail) != canonical_json({"coordinator": coordinator.to_dict()})
            or intent.last_error
            or not (
                (intent.state is MigrationOperationState.PENDING and intent.stage == _PENDING and not intent.result)
                or (
                    intent.state is MigrationOperationState.COMMITTED
                    and intent.stage == _COMMITTED
                    and intent.result == {"coordinator_hash": coordinator.content_hash}
                )
            )
        ):
            raise MigrationConflictError("Archive restore coordinator intent changed")
        return coordinator

    def _require_archive_coordinator_acceptance(self, connection, acceptance: CompanyArchiveSourceAcceptanceReceipt) -> None:
        row = connection.execute(
            """SELECT frozen_at FROM data_version WHERE data_version_id = ? AND project_id = ?
                AND state = 'FROZEN' AND optimistic_revision = ? AND source_package_hash = ?""",
            [
                acceptance.data_version_id, acceptance.project_id,
                acceptance.expected_data_version_revision + 1, acceptance.package_hash,
            ],
        ).fetchone()
        rows = self._rows(
            connection, "SELECT * FROM project_operation_intent WHERE operation_id = ?",
            [acceptance.operation_id],
        )
        intent = self._intent_from_row(rows[0]) if len(rows) == 1 else None
        if (
            row is None or intent is None
            or intent.state is not MigrationOperationState.COMMITTED
            or intent.stage != "SOURCE_PACKAGE_FROZEN"
            or intent.last_error
            or acceptance.require_intent(intent) != datetime.fromisoformat(str(row[0]))
        ):
            raise MigrationConflictError("The exact archive source acceptance changed")

    @staticmethod
    def _archive_coordinator_roots(
        coordinator: CompanyArchiveRestoreCoordinator,
    ) -> tuple[MigrationRun, MigrationWorkspace]:
        receipt = coordinator.acceptance
        label = "Multi-company archive restore"
        now = coordinator.created_at
        return (
            MigrationRun(
                coordinator.migration_run_id, receipt.project_id, receipt.data_version_id,
                coordinator.run_number, MigrationRunPurpose.AUTHORING, label,
                MigrationRunState.DRAFT, None, None, 1, now, now,
            ),
            MigrationWorkspace(
                coordinator.workspace_id, receipt.project_id, receipt.data_version_id,
                coordinator.migration_run_id, None, label, MigrationWorkspaceState.OPEN,
                1, now, now,
            ),
        )

    def _insert_archive_coordinator_roots(self, connection, coordinator, actor) -> MigrationWorkspace:
        run, workspace = self._archive_coordinator_roots(coordinator)
        for identity in (run.migration_run_id, workspace.workspace_id):
            self._assert_identity_available(connection, identity)
        connection.execute("INSERT INTO migration_run_identity VALUES (?)", [run.migration_run_id])
        connection.execute(
            "INSERT INTO migration_run VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._run_values(run),
        )
        connection.execute("INSERT INTO migration_workspace_identity VALUES (?)", [workspace.workspace_id])
        connection.execute(
            "INSERT INTO migration_workspace VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._workspace_values(workspace),
        )
        revision = self._advance_project(
            connection, workspace.project_id, coordinator.expected_project_revision, coordinator.created_at,
        )
        for kind, identity in (("MIGRATION_RUN", run.migration_run_id), ("MIGRATION_WORKSPACE", workspace.workspace_id)):
            self._insert_event(
                connection, project_id=workspace.project_id, aggregate_kind=kind,
                aggregate_id=identity, aggregate_revision=1, event_type="COMPANY_ARCHIVE_COORDINATOR_RESERVED",
                detail={"operation_id": coordinator.operation_id, "project_revision": revision},
                actor=actor, occurred_at=coordinator.created_at,
            )
        return workspace

    def _require_archive_coordinator_roots(self, connection, coordinator):
        run, workspace = self._archive_coordinator_roots(coordinator)
        runs = {
            str(row["migration_run_id"]): self._run_from_row(row)
            for row in self._rows(connection, "SELECT * FROM migration_run WHERE data_version_id = ?", [run.data_version_id])
        }
        workspaces = {
            str(row["workspace_id"]): self._workspace_from_row(row)
            for row in self._rows(connection, "SELECT * FROM migration_workspace WHERE data_version_id = ?", [run.data_version_id])
        }
        if (
            runs.pop(run.migration_run_id, None) != run
            or workspaces.pop(workspace.workspace_id, None) != workspace
            or connection.execute(
                """SELECT EXISTS(SELECT 1 FROM odoo_workspace_database_binding b
                                  JOIN migration_workspace w ON w.workspace_id = b.workspace_id
                                 WHERE w.data_version_id = ? AND
                                     (b.workspace_id <> ? OR b.role <> 'DESTINATION' OR b.project_id <> ?))
                       OR EXISTS(SELECT 1 FROM migration_run_target_setup WHERE migration_run_id = ?)""",
                [workspace.data_version_id, workspace.workspace_id, workspace.project_id, run.migration_run_id],
            ).fetchone() != (False,)
        ):
            raise MigrationConflictError("The archive restore has incompatible or changed local roots")
        require_archive_child_roots(self, connection, coordinator, runs, workspaces)
        return run, workspace

    def _require_archive_coordinator_owner_in_transaction(
        self, connection, project_id: str, data_version_id: str, origin: CompanyArchiveSourceOrigin,
    ) -> tuple[CompanyArchiveRestoreCoordinator, MigrationOperationState]:
        """Archive sources may have only the exact coordinator and journal-owned children."""
        intent = self._archive_coordinator_intent(connection, data_version_id)
        if intent is None:
            raise MigrationConflictError("The archive DataVersion has incompatible ordinary run ownership")
        coordinator = self._decode_archive_coordinator(intent, project_id, data_version_id)
        if coordinator.acceptance.archive_origin != origin:
            raise MigrationConflictError("The archive restore source owner changed")
        self._require_archive_coordinator_acceptance(connection, coordinator.acceptance)
        self._require_archive_coordinator_roots(connection, coordinator)
        return coordinator, intent.state
