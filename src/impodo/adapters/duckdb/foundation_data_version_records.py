"""Persist Data version root records through the shared registry coordinator."""

from __future__ import annotations

import duckdb

from impodo.application.data_version.source_packages import SourcePackageState
from impodo.domain.odoo_saved_data_retention import SavedOdooVersionRetiredError
from impodo.domain.project.foundation import (
    MigrationConflictError,
    require_revision,
    require_uuid,
    utc_now,
)
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.workbench import SourceMode

from ...domain.data_version.models import DataVersion
from .foundation_repository_mixin import FoundationRepositoryMixin


def retire_replaced_company_acceptances(
    connection: duckdb.DuckDBPyConnection,
    data_version_id: str,
    replacement_revision: int,
) -> bool:
    """Retire only pending group receipts disproved by a newer draft revision."""
    return (
        connection.execute(
            """UPDATE project_operation_intent
               SET state = 'FAILED', stage = 'STALE', updated_at = ?
             WHERE owner_kind = 'DATA_VERSION' AND owner_id = ?
               AND kind = 'DATA_VERSION_FREEZE' AND state = 'PENDING'
               AND try_cast(json_extract_string(detail_json, '$.company_acceptance.package_revision') AS BIGINT) < ?
             RETURNING operation_id""",
            [utc_now().isoformat(), data_version_id, replacement_revision],
        ).fetchone()
        is not None
    )


class FoundationDataVersionRecords(FoundationRepositoryMixin):
    """Own Data version numbering, reads, and optimistic-revision persistence."""

    def next_data_version_number(self, project_id: str) -> int:
        return self._next_number(project_id, "data_version", "version_number")

    def get_data_version(self, data_version_id: str) -> DataVersion:
        data_version = self._get_data_version_registry(data_version_id)
        self.database.ensure_data_version_store(data_version)
        return data_version

    def _get_data_version_registry(
        self, data_version_id: str, *, require_reusable: bool = False
    ) -> DataVersion:
        data_version_id = require_uuid(data_version_id, "data_version_id")
        with self.database.connect(self.registry_path) as connection:
            if require_reusable:
                rows = self._rows(
                    connection,
                    """SELECT d.*, EXISTS(
                           SELECT 1 FROM saved_odoo_version_retirement
                           WHERE data_version_id = d.data_version_id
                       ) AS saved_version_retired,
                       EXISTS(SELECT 1 FROM project_operation_intent i
                              WHERE i.owner_id = d.data_version_id AND i.owner_kind = 'DATA_VERSION'
                                AND i.project_id = d.project_id AND i.kind = 'COMPANY_ARCHIVE_SOURCE_ROOT'
                                AND i.state IN ('PENDING', 'COMMITTED')) AS archive_source_reserved
                       FROM data_version d WHERE d.data_version_id = ?""",
                    [data_version_id],
                )
                if not rows:
                    self._raise_missing_identity(connection, data_version_id)
                row = rows[0]
                if row.pop("saved_version_retired"):
                    raise SavedOdooVersionRetiredError()
                if row.pop("archive_source_reserved"):
                    raise MigrationConflictError("An archived company DataVersion requires the archive group restore workflow")
            else:
                row = self._exact_row(
                    connection,
                    table="data_version",
                    id_column="data_version_id",
                    identity=data_version_id,
                    expected_kind="DATA_VERSION",
                )
        return self._data_version_from_row(row)

    def list_data_versions(self, project_id: str) -> tuple[DataVersion, ...]:
        project_id = require_uuid(project_id, "project_id")
        with self.database.connect(self.registry_path) as connection:
            self._require_project(connection, project_id)
            rows = self._rows(
                connection,
                "SELECT * FROM data_version WHERE project_id = ? "
                "ORDER BY version_number",
                [project_id],
            )
        return tuple(self._data_version_from_row(row) for row in rows)

    def draft_source_summary(
        self, data_version: DataVersion, workspace_id: str
    ) -> tuple[SourceMode, bool] | None:
        """Offer source setup only for a provisioned engine and initialized delivery."""
        workspace = self.database.workspace_directory(
            data_version.project_id, workspace_id
        )
        if not (workspace / "workspace-engine.duckdb").is_file():
            return None
        path = self.database.ensure_data_version_store(data_version)
        with self.database.connect(path) as connection:
            row = connection.execute(
                """
                SELECT origin, EXISTS (SELECT 1 FROM source_package_file)
                  FROM source_package_state
                 WHERE singleton_id = 1 AND revision > 0
                """
            ).fetchone()
        return (SourceMode(row[0]), bool(row[1])) if row and row[0] else None

    def save_data_version(
        self,
        data_version: DataVersion,
        *,
        expected_revision: int,
        event_type: str,
        actor: Actor,
    ) -> DataVersion:
        expected_revision = require_revision(expected_revision)
        if data_version.optimistic_revision != expected_revision:
            raise MigrationConflictError("DataVersion revision is stale")
        new_revision = expected_revision + 1
        sql = """
                UPDATE data_version
                   SET label = ?, export_as_of = ?, state = ?,
                       source_package_hash = ?, optimistic_revision = ?,
                       updated_at = ?, frozen_at = ?
                 WHERE data_version_id = ? AND optimistic_revision = ?
                   AND NOT EXISTS (
                       SELECT 1 FROM project_operation_intent archive
                        WHERE archive.owner_kind = 'DATA_VERSION'
                          AND archive.owner_id = data_version.data_version_id
                          AND archive.kind = 'COMPANY_ARCHIVE_SOURCE_ROOT'
                          AND archive.state IN ('PENDING', 'COMMITTED')
                   )
                   AND NOT EXISTS (
                       SELECT 1 FROM project_operation_intent intent
                        WHERE intent.owner_kind = 'DATA_VERSION'
                          AND intent.owner_id = data_version.data_version_id
                          AND intent.kind = 'DATA_VERSION_FREEZE'
                          AND intent.state = 'PENDING'
                          AND json_extract_string(intent.detail_json, '$.company_acceptance.operation_id') IS NOT NULL
                   )
                 RETURNING data_version_id
                """
        parameters = [
            data_version.label,
            data_version.export_as_of,
            data_version.state.value,
            data_version.source_package_hash,
            new_revision,
            data_version.updated_at.isoformat(),
            self._time(data_version.frozen_at),
            data_version.data_version_id,
            expected_revision,
        ]
        with self._registry_transactions.transaction() as connection:
            updated = connection.execute(sql, parameters).fetchone()
            if updated is None and self._recover_replaced_company_acceptance(
                connection, data_version
            ):
                updated = connection.execute(sql, parameters).fetchone()
            if updated is None:
                raise MigrationConflictError("DataVersion changed; reload and retry")
            self._insert_event(
                connection,
                project_id=data_version.project_id,
                aggregate_kind="DATA_VERSION",
                aggregate_id=data_version.data_version_id,
                aggregate_revision=new_revision,
                event_type=event_type,
                detail={},
                actor=actor,
                occurred_at=data_version.updated_at,
            )
        return self.get_data_version(data_version.data_version_id)

    def _recover_replaced_company_acceptance(
        self,
        connection: duckdb.DuckDBPyConnection,
        data_version: DataVersion,
    ) -> bool:
        # Ordinary successful metadata updates never enter this recovery path.
        # Only a pending company intent warrants opening the source store.
        pending = connection.execute(
            """SELECT 1 FROM project_operation_intent
                 WHERE owner_kind = 'DATA_VERSION' AND owner_id = ?
                   AND kind = 'DATA_VERSION_FREEZE' AND state = 'PENDING'
                   AND json_extract_string(detail_json, '$.company_acceptance.operation_id') IS NOT NULL
                 LIMIT 1""",
            [data_version.data_version_id],
        ).fetchone()
        if pending is None:
            return False
        package = self.get_source_package(data_version.data_version_id)
        if (
            package is None
            or package.project_id != data_version.project_id
            or package.state is not SourcePackageState.DRAFT
            or package.odoo_company_scope is None
        ):
            return False
        return retire_replaced_company_acceptances(
            connection,
            data_version.data_version_id,
            package.revision,
        )
