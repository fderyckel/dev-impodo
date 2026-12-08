"""Reserve and publish exact generation-bound multi-company source acceptance."""

from __future__ import annotations

import json
from datetime import datetime

import duckdb

from impodo.application.data_version.company_acceptance_receipt import (
    CompanyArchiveSourceAcceptanceReceipt,
    CompanyCaptureAcceptanceReceipt,
    CompanySourceAcceptanceReceipt,
    decode_company_capture_acceptance,
)
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    SourcePackageState,
)
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBindingRole,
    OdooDatabaseGenerationConflict,
)
from impodo.domain.project.foundation import (
    FaultInjector,
    MigrationConflictError,
    MigrationFoundationError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
    require_uuid,
    utc_now,
)
from impodo.domain.shared.access import Actor

from ...domain.data_version.models import (
    DataVersion,
    DataVersionState,
)
from .foundation_data_version_records import retire_replaced_company_acceptances
from .foundation_repository_mixin import FoundationRepositoryMixin
from .odoo_database_binding_repository import DuckDbOdooDatabaseBindingRepository


class FoundationCompanyAcceptanceCommands(FoundationRepositoryMixin):
    """Own the company acceptance admission; reuse the existing freeze journal."""

    def accepted_company_source_workspaces(self, project_id: str) -> dict[str, str]:
        """Project only committed group-source owners from the value-free registry.

        The result selects a navigation destination, never grants access to the
        source package or proves current Odoo authority. The group entrypoint
        separately authenticates the frozen acceptance before reading evidence.
        """
        project_id = require_uuid(project_id, "project_id")
        with self.database.connect(self.registry_path) as connection:
            rows = self._rows(connection, """
                SELECT i.*, d.source_package_hash AS current_package_hash,
                       d.optimistic_revision AS current_data_revision,
                       d.frozen_at AS current_frozen_at,
                       w.workspace_id AS accepted_workspace_id
                  FROM project_operation_intent i
                  JOIN data_version d ON d.data_version_id = i.owner_id
                  JOIN migration_workspace w
                    ON w.workspace_id = json_extract_string(i.detail_json, '$.company_acceptance.source_workspace_id')
                   AND w.data_version_id = d.data_version_id
                 WHERE i.project_id = ? AND d.project_id = ? AND w.project_id = ?
                   AND i.owner_kind = 'DATA_VERSION' AND i.kind = 'DATA_VERSION_FREEZE'
                   AND i.state = 'COMMITTED' AND i.stage = 'SOURCE_PACKAGE_FROZEN'
                   AND i.last_error = '' AND d.state = 'FROZEN'
            """, [project_id, project_id, project_id])
        result: dict[str, str] = {}
        for row in rows:
            intent = self._intent_from_row(row)
            receipt = CompanySourceAcceptanceReceipt.from_dict(intent.detail.get("company_acceptance"))
            if (
                receipt.project_id != project_id
                or receipt.package_hash != row["current_package_hash"]
                or receipt.expected_data_version_revision + 1 != row["current_data_revision"]
                or receipt.require_intent(intent) != datetime.fromisoformat(str(row["current_frozen_at"]))
                or receipt.source_workspace_id != row["accepted_workspace_id"]
                or receipt.data_version_id in result
            ):
                raise MigrationConflictError("The accepted company source navigation evidence changed")
            result[receipt.data_version_id] = receipt.source_workspace_id
        return result

    def freeze_company_source_package(
        self,
        data_version_id: str,
        *,
        receipt: CompanyCaptureAcceptanceReceipt,
        expected_data_version_revision: int,
        expected_package_revision: int,
        operation_id: str,
        request_hash: str,
        actor: Actor,
        fault: FaultInjector | None = None,
    ) -> DataVersionSourcePackage:
        """Accept only a fully authenticated group through the shared freeze journal."""
        if (
            receipt.data_version_id != data_version_id
            or receipt.package_revision != expected_package_revision
            or receipt.expected_data_version_revision != expected_data_version_revision
            or receipt.operation_id != operation_id
            or receipt.request_hash != request_hash
        ):
            raise MigrationOperationReplayError(
                "Company acceptance request does not match its receipt"
            )
        data_version = self._get_data_version_registry(data_version_id)
        package = self.get_source_package(data_version_id)
        if package is None:
            raise MigrationConflictError("Source package is not assembled")
        try:
            package.require_company_capture_acceptance(receipt)
        except MigrationFoundationError:
            if package.state is SourcePackageState.DRAFT and (
                package.content_hash != receipt.package_hash
                or package.revision != receipt.package_revision
            ):
                self._fail_company_acceptance(receipt, actor=actor)
            raise
        try:
            intent = self._reserve_company_acceptance(
                data_version, package, receipt, actor=actor
            )
            if intent.state is MigrationOperationState.COMMITTED:
                if (
                    package.state is not SourcePackageState.FROZEN
                    or data_version.state is not DataVersionState.FROZEN
                    or data_version.source_package_hash != receipt.package_hash
                    or data_version.optimistic_revision
                    != receipt.expected_data_version_revision + 1
                    or data_version.frozen_at != package.frozen_at
                ):
                    raise MigrationConflictError(
                        "Committed company source acceptance is missing"
                    )
                return package
            self._fault(fault, "INTENT_RESERVED")
            with self._registry_transactions.transaction() as connection:
                self._fence_company_data_version(connection, receipt)
                if package.state is SourcePackageState.DRAFT or isinstance(receipt, CompanyArchiveSourceAcceptanceReceipt):
                    self._fence_company_authority(connection, receipt)
                self._freeze_source_store(
                    data_version,
                    package_hash=receipt.package_hash,
                    expected_package_revision=receipt.package_revision,
                    frozen_at=datetime.fromisoformat(str(intent.detail["frozen_at"])),
                    actor=actor,
                    company_acceptance=receipt,
                )
                self._fault(fault, "STORE_CREATED")
                self._commit_source_freeze(
                    connection, data_version, intent, actor=actor
                )
        except OdooDatabaseGenerationConflict:
            # A generation reset before the source store freezes invalidates
            # a pending acceptance. An exact already-frozen replay never takes
            # this path and retains its historical authority.
            latest = self.get_source_package(data_version_id)
            if latest is not None and latest.state is SourcePackageState.DRAFT:
                self._fail_company_acceptance(receipt, actor=actor)
            raise
        except (duckdb.TransactionException, duckdb.ConstraintException) as error:
            raise MigrationConflictError(
                "Company source acceptance changed concurrently; retry the same operation"
            ) from error
        except MigrationConflictError:
            latest = self.get_source_package(data_version_id)
            if (
                latest is not None
                and latest.state is SourcePackageState.DRAFT
                and (
                    latest.content_hash != receipt.package_hash
                    or latest.revision != receipt.package_revision
                )
            ):
                self._fail_company_acceptance(receipt, actor=actor)
            raise
        self._fault(fault, "REGISTRY_COMMITTED")
        frozen = self.get_source_package(data_version_id)
        if frozen is None or frozen.state is not SourcePackageState.FROZEN:
            raise MigrationConflictError("Frozen company source package is missing")
        frozen.require_company_capture_acceptance(receipt)
        return frozen

    def _reserve_company_acceptance(
        self,
        data_version: DataVersion,
        package: DataVersionSourcePackage,
        receipt: CompanyCaptureAcceptanceReceipt,
        *,
        actor: Actor,
    ) -> MigrationOperationIntent:
        detail = {
            "data_version_id": data_version.data_version_id,
            "frozen_at": utc_now().isoformat(),
            "package_hash": receipt.package_hash,
            "package_revision": receipt.package_revision,
            "company_acceptance": receipt.to_dict(),
        }
        # Keep the exact draft source tuple fenced until the durable registry
        # reservation commits. Both transactions are local; neither spans
        # artifact validation or external work.
        path = self.database.ensure_data_version_store(data_version)
        with self.database.connect(path) as source_connection:
            source_connection.begin()
            try:
                with self._registry_transactions.transaction() as connection:
                    intent = self._reserve_company_acceptance_intent(
                        connection,
                        source_connection,
                        package,
                        receipt,
                        detail,
                        actor,
                    )
            except BaseException:
                source_connection.rollback()
                raise
            else:
                source_connection.commit()
        return intent

    def _reserve_company_acceptance_intent(
        self,
        connection: duckdb.DuckDBPyConnection,
        source_connection: duckdb.DuckDBPyConnection,
        package: DataVersionSourcePackage,
        receipt: CompanyCaptureAcceptanceReceipt,
        detail: dict[str, object],
        actor: Actor,
    ) -> MigrationOperationIntent:
        existing = connection.execute(
            "SELECT operation_id FROM project_operation_intent WHERE operation_id = ?",
            [receipt.operation_id],
        ).fetchone()
        if existing is None:
            if package.state is not SourcePackageState.DRAFT:
                raise MigrationConflictError(
                    "Frozen source packages cannot be accepted again"
                )
            self._fence_company_data_version(connection, receipt)
            self._fence_company_authority(connection, receipt)
            source = source_connection.execute(
                """UPDATE source_package_state SET revision = revision
                     WHERE singleton_id = 1 AND state = 'DRAFT' AND revision = ?
                       AND package_hash = ? AND odoo_company_scope_json IS NOT NULL
                     RETURNING revision""",
                [receipt.package_revision, receipt.package_hash],
            ).fetchone()
            if source != (receipt.package_revision,):
                raise MigrationConflictError("Source package changed before acceptance")
            self._require_no_other_company_acceptance(connection, receipt)
        intent = self._reserve_intent(
            operation_id=receipt.operation_id,
            project_id=receipt.project_id,
            owner_kind="DATA_VERSION",
            owner_id=receipt.data_version_id,
            kind=MigrationOperationKind.DATA_VERSION_FREEZE,
            request_hash=receipt.request_hash,
            expected_revision=receipt.expected_data_version_revision,
            detail=detail,
            actor=actor,
            connection=connection,
        )
        self._require_company_intent(intent, receipt, actor)
        return intent

    @staticmethod
    def _require_company_intent(
        intent: MigrationOperationIntent,
        receipt: CompanyCaptureAcceptanceReceipt,
        actor: Actor,
    ) -> None:
        if (
            intent.actor.issuer != actor.identity.issuer
            or intent.actor.subject_id != actor.identity.subject_id
        ):
            raise MigrationOperationReplayError(
                "Company acceptance intent is stale or belongs to another request"
            )
        receipt.require_intent(intent)

    @staticmethod
    def _fence_company_data_version(
        connection: duckdb.DuckDBPyConnection, receipt: CompanyCaptureAcceptanceReceipt
    ) -> None:
        # Lock the same root row updated by metadata edits and competing
        # acceptances before reserving or publishing an exact group freeze.
        changed = connection.execute(
            """UPDATE data_version SET optimistic_revision = optimistic_revision
                 WHERE data_version_id = ? AND project_id = ? AND state = 'DRAFT'
                   AND source_package_hash IS NULL AND optimistic_revision = ?
                 RETURNING data_version_id""",
            [
                receipt.data_version_id,
                receipt.project_id,
                receipt.expected_data_version_revision,
            ],
        ).fetchone()
        if changed != (receipt.data_version_id,):
            raise MigrationConflictError("DataVersion changed before source acceptance")

    def _fence_company_authority(
        self, connection: duckdb.DuckDBPyConnection, receipt: CompanyCaptureAcceptanceReceipt
    ) -> None:
        if isinstance(receipt, CompanyArchiveSourceAcceptanceReceipt):
            self._fence_archive_company_source(connection, receipt)
            return
        owner = connection.execute(
            """UPDATE migration_workspace SET optimistic_revision = optimistic_revision
                 WHERE workspace_id = ? AND project_id = ? AND data_version_id = ? AND state = 'OPEN'
                 RETURNING workspace_id""",
            [receipt.source_workspace_id, receipt.project_id, receipt.data_version_id],
        ).fetchone()
        if owner != (receipt.source_workspace_id,):
            raise MigrationConflictError(
                "Company acceptance belongs to another or closed source workspace"
            )
        DuckDbOdooDatabaseBindingRepository.fence_current_binding(
            connection,
            workspace_id=receipt.source_workspace_id,
            project_id=receipt.project_id,
            role=OdooDatabaseBindingRole.SOURCE,
            scope_hash=receipt.database_scope_hash,
            organization_id=receipt.organization_id,
            expected_binding_hash=receipt.source_binding_hash,
            expected_generation_hash=receipt.generation_hash,
        )

    @staticmethod
    def _require_no_other_company_acceptance(
        connection: duckdb.DuckDBPyConnection, receipt: CompanyCaptureAcceptanceReceipt
    ) -> None:
        rows = connection.execute(
            """SELECT operation_id, detail_json FROM project_operation_intent
                 WHERE owner_kind = 'DATA_VERSION' AND owner_id = ?
                   AND kind = 'DATA_VERSION_FREEZE' AND state = 'PENDING'
                 LIMIT 2""",
            [receipt.data_version_id],
        ).fetchall()
        if len(rows) > 1:
            raise MigrationConflictError(
                "Multiple pending source acceptances require review"
            )
        if rows:
            operation_id, detail = rows[0]
            previous = decode_company_capture_acceptance(
                json.loads(str(detail)).get("company_acceptance")
            )
            if (
                previous.operation_id != operation_id
                or previous.data_version_id != receipt.data_version_id
                or previous.project_id != receipt.project_id
                or previous.package_revision >= receipt.package_revision
            ):
                raise MigrationConflictError(
                    "Resume the pending company source acceptance before accepting again"
                )
            # A newly published draft cannot satisfy the earlier exact CAS.
            # Retire only that stale intent; never retire an uncertain frozen result.
            retire_replaced_company_acceptances(
                connection,
                receipt.data_version_id,
                receipt.package_revision,
            )

    def _fail_company_acceptance(
        self, receipt: CompanyCaptureAcceptanceReceipt, *, actor: Actor
    ) -> None:
        with self._registry_transactions.transaction() as connection:
            connection.execute(
                """UPDATE project_operation_intent SET state = 'FAILED', stage = 'STALE', updated_at = ?
                     WHERE operation_id = ? AND owner_id = ? AND project_id = ? AND request_hash = ?
                       AND owner_kind = 'DATA_VERSION' AND kind = 'DATA_VERSION_FREEZE' AND state = 'PENDING'
                       AND actor_issuer = ? AND actor_subject = ?""",
                [
                    utc_now().isoformat(),
                    receipt.operation_id,
                    receipt.data_version_id,
                    receipt.project_id,
                    receipt.request_hash,
                    actor.identity.issuer,
                    actor.identity.subject_id,
                ],
            )
