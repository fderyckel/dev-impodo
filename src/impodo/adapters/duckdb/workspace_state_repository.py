"""Persist mutable mapping-engine state inside one MigrationWorkspace."""

from __future__ import annotations

import json
import shutil
from collections.abc import Sequence
from pathlib import Path

import duckdb

from impodo.domain.odoo.company import OdooCompanySelection
from impodo.domain.odoo_capture import OdooCaptureSelection
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipScope,
    OdooRelationshipScopeError,
)
from impodo.domain.odoo_source_capture import (
    OdooSourceCaptureConfigurationError,
    validate_odoo_capture_selection_reference,
)
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.contracts import OdooModelCatalog, OdooSchemaCatalog
from impodo.domain.workspace.workbench import (
    SourceFile,
    SourceMode,
    WorkspaceState,
    WorkspaceStateConflictError,
    WorkspaceStateError,
    WorkspaceStateNotFoundError,
    WorkspaceStatus,
)

from .repository import DuckDbRepository
from .serialization import _workspace_values, decode_workspace_state
from .transfer_navigation import save_transfer_navigation


class WorkspaceStateRepository(DuckDbRepository):
    """Own mutable workspace state and its downstream invalidation."""

    _ENGINE_DIRECTORIES = (
        "inbox",
        "staging",
        "snapshots",
        "protected",
        "reports",
        "audit",
    )

    def can_restore_to_declared_database(
        self, workspace_id: str, *, base_url: str, database: str,
    ) -> bool:
        """An isolated engine has no Organization database-declaration authority."""
        return False

    def get_current_odoo_relationship_scope(
        self,
        workspace_id: str,
    ) -> OdooRelationshipScope | None:
        """Return the current immutable field-level relationship decisions."""

        value = self._read_singleton_json(
            workspace_id,
            """
            SELECT revision.scope_json
              FROM odoo_relationship_scope_current AS current_scope
              JOIN odoo_relationship_scope_revision AS revision
                ON revision.scope_id = current_scope.scope_id
               AND revision.version = current_scope.version
             WHERE current_scope.singleton_id = 1
            """,
        )
        if value is None:
            return None
        try:
            return OdooRelationshipScope.from_json(value)
        except OdooRelationshipScopeError as error:
            raise WorkspaceStateError(
                "Stored Odoo relationship decisions are invalid"
            ) from error

    def initialize_workbench(
        self,
        workspace: WorkspaceState,
        *,
        actor: Actor,
    ) -> None:
        """Initialize one isolated mapping workbench engine.

        The browser uses ``MigrationWorkspaceStateRepository``, whose override
        first verifies the owning Project and MigrationWorkspace. This base
        operation remains useful for isolated repository tests and tools that
        deliberately exercise only the contained workbench boundary.
        """

        directory = self.workspace_directory(workspace.workspace_id)
        database_path = directory / "workspace-engine.duckdb"
        if database_path.is_file():
            raise WorkspaceStateError("MigrationWorkspace engine already exists")
        created_root = False
        created: list[Path] = []
        try:
            directory.mkdir(exist_ok=False)
            created_root = True
            for name in self._ENGINE_DIRECTORIES:
                child = directory / name
                child.mkdir()
                created.append(child)
            (directory / "protected").chmod(0o700)
            with self._connect(database_path) as connection:
                self._initialize_workspace_database(connection)
                self._insert_workspace(connection, workspace)
                self._insert_audit(
                    connection,
                    workspace,
                    event_type="MIGRATION_WORKSPACE_ENGINE_CREATED",
                    detail="",
                    actor=actor,
                )
        except Exception:
            database_path.unlink(missing_ok=True)
            if created_root:
                shutil.rmtree(directory, ignore_errors=True)
            raise

    def get(self, workspace_id: str) -> WorkspaceState:
        """Return current mutable state from one initialized workspace engine."""

        database_path = (
            self.workspace_directory(workspace_id) / "workspace-engine.duckdb"
        )
        if not database_path.is_file():
            raise WorkspaceStateNotFoundError("MigrationWorkspace engine not found")
        with self._connect(database_path) as connection:
            self._ensure_workspace_database_schema(connection)
            row = connection.execute(
                "SELECT * FROM workspace_projection_cache"
            ).fetchone()
            if row is None:
                raise WorkspaceStateNotFoundError("MigrationWorkspace engine not found")
            columns = [item[0] for item in connection.description]
            source_rows = connection.execute(
                """
                SELECT file_id, display_name, stored_name, size_bytes, sha256,
                       received_at
                  FROM source_file
                 ORDER BY received_at, file_id
                """
            ).fetchall()
        return decode_workspace_state(
            dict(zip(columns, row, strict=True)),
            source_rows,
            workspace_id=workspace_id,
        )

    def assert_workspace_mutable(self, workspace_id: str) -> None:
        """Reject changes to a locally closed workspace-engine state."""

        if self.get(workspace_id).status is WorkspaceStatus.CLOSED:
            raise WorkspaceStateError("This MigrationWorkspace is closed and read-only")

    def unused_capture_revision(self, workspace_id: str) -> int:
        """Check the capture cache and durable downstream work without loading rows."""
        database_path = self.workspace_directory(workspace_id) / "workspace-engine.duckdb"
        if not database_path.is_file():
            raise WorkspaceStateNotFoundError("MigrationWorkspace engine not found")
        with self._connect(database_path) as connection:
            self._ensure_workspace_database_schema(connection)
            row = connection.execute(
                """SELECT revision FROM workspace_projection_cache
                   WHERE singleton_id = 1 AND source_mode = 'ODOO' AND status = 'REGISTERED'
                     AND approval_status = 'NOT_STARTED'
                     AND destination_odoo_connection_mode IS NULL
                     AND destination_odoo_base_url = '' AND destination_odoo_database = ''
                     AND destination_verified_target_hash = '' AND destination_verified_at IS NULL
                     AND mapping_version IS NULL AND current_run_id IS NULL
                     AND destination_match_plan_json IS NULL AND transfer_order_plan_json IS NULL
                     AND transfer_review_package_json IS NULL AND transfer_review_approval_json IS NULL
                     AND transfer_preflight_report_json IS NULL
                     AND NOT EXISTS(SELECT 1 FROM mapping_working_draft)
                     AND NOT EXISTS(SELECT 1 FROM mapping_revision)
                     AND NOT EXISTS(SELECT 1 FROM mapping_mutation_receipt)
                     AND NOT EXISTS(SELECT 1 FROM mapping_submission)
                     AND NOT EXISTS(SELECT 1 FROM canonical_staging_run)
                     AND NOT EXISTS(SELECT 1 FROM preparation_session)
                     AND NOT EXISTS(SELECT 1 FROM quality_run)
                     AND NOT EXISTS(SELECT 1 FROM normalization_run)
                     AND NOT EXISTS(SELECT 1 FROM readiness_run)
                     AND NOT EXISTS(SELECT 1 FROM execution_run)"""
            ).fetchone()
        if row is None:
            raise WorkspaceStateError(
                "This internal capture has authoring or execution evidence, or cannot be verified. Keep its workspace open."
            )
        return int(row[0])

    def has_audit_event(self, workspace_id: str, event_type: str) -> bool:
        """Return whether the workspace recorded the exact lifecycle event."""

        database_path = (
            self.workspace_directory(workspace_id) / "workspace-engine.duckdb"
        )
        if not database_path.is_file():
            raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
        with self._connect(database_path) as connection:
            self._ensure_workspace_database_schema(connection)
            row = connection.execute(
                """
                SELECT EXISTS (
                    SELECT 1
                      FROM audit_event
                     WHERE event_type = ?
                )
                """,
                [event_type],
            ).fetchone()
        return bool(row and row[0])

    def record_credential_event(
        self,
        workspace_id: str,
        *,
        event_type: str,
        detail: str,
        actor: Actor,
    ) -> None:
        """Append a credential event without mutating workspace semantics."""

        database_path = (
            self.workspace_directory(workspace_id) / "workspace-engine.duckdb"
        )
        if not database_path.is_file():
            raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
        with self._connect(database_path) as connection:
            self._ensure_workspace_database_schema(connection)
            connection.begin()
            try:
                self._insert_workspace_audit(
                    connection,
                    revision=self._workspace_revision(connection),
                    event_type=event_type,
                    detail=detail,
                    actor=actor,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def save(
        self,
        workspace: WorkspaceState,
        *,
        expected_revision: int,
        event_type: str,
        event_detail: str,
        actor: Actor,
    ) -> None:
        """Save one optimistic lifecycle change and invalidate affected evidence.

        Target changes retire current schema/mapping/staging evidence.
        Successful registration also refreshes the portable registration
        manifest.
        """

        database_path = (
            self.workspace_directory(workspace.workspace_id) / "workspace-engine.duckdb"
        )
        if not database_path.is_file():
            raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
        with self._connect(database_path) as connection:
            self._ensure_workspace_database_schema(connection)
            connection.begin()
            try:
                current = connection.execute(
                    """
                    SELECT revision, data_classification, retention_days,
                           odoo_connection_mode, odoo_base_url,
                           odoo_database, intended_applications,
                           intended_models
                      FROM workspace_projection_cache
                    """
                ).fetchone()
                if current is None:
                    raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
                if current[0] != expected_revision:
                    raise WorkspaceStateConflictError(
                        "The workspace was modified by another request"
                    )
                if event_type == "WORKSPACE_COMPANY_UPDATED":
                    active = connection.execute(
                        "SELECT status FROM execution_run AS run "
                        "WHERE run_id IN (SELECT run_id FROM execution_current) "
                        "AND (status IN ('RUNNING', 'OUTCOME_UNKNOWN') OR EXISTS ("
                        "SELECT 1 FROM execution_row AS item WHERE item.run_id = run.run_id "
                        "AND item.status IN ('IN_FLIGHT', 'PARTIALLY_APPLIED', 'OUTCOME_UNKNOWN')))"
                    ).fetchone()
                    if active is not None:
                        raise WorkspaceStateError("Verify or finish the current load before changing its Odoo company")
                    company = workspace.destination_company if workspace.source_mode is SourceMode.ODOO else workspace.odoo_company
                    if company is None:
                        raise WorkspaceStateError("Choose an Odoo company")
                    connection.execute(
                        "INSERT INTO odoo_company_binding VALUES (?, ?) ON CONFLICT DO NOTHING",
                        [company.binding_hash, company.to_json()],
                    )
                target_changed = event_type == "WORKSPACE_TARGET_UPDATED" and (
                    str(current[3] or "")
                    != (
                        workspace.odoo_connection_mode.value
                        if workspace.odoo_connection_mode
                        else ""
                    )
                    or str(current[4]) != workspace.odoo_base_url
                    or str(current[5]) != workspace.odoo_database
                    or tuple(json.loads(str(current[6])))
                    != workspace.intended_applications
                    or tuple(json.loads(str(current[7]))) != workspace.intended_models
                )
                governance_changed = (
                    str(current[1]) != workspace.data_classification.value
                    or int(current[2]) != workspace.retention_days
                )
                self._update_workspace(connection, workspace)
                if target_changed:
                    connection.execute("DELETE FROM odoo_schema_catalog")
                    connection.execute("DELETE FROM odoo_capture_selection_current")
                    connection.execute("DELETE FROM odoo_capture_manifest_current")
                    connection.execute("DELETE FROM schema_governance_current")
                    connection.execute("DELETE FROM mapping_current")
                    connection.execute("DELETE FROM supporting_lookup_current")
                    self._invalidate_canonical_staging(
                        connection,
                        reason="WORKSPACE_TARGET_CHANGED",
                    )
                elif event_type == "WORKSPACE_COMPANY_UPDATED":
                    connection.execute("DELETE FROM supporting_lookup_current")
                    self._invalidate_canonical_staging(connection, reason="WORKSPACE_COMPANY_CHANGED")
                elif governance_changed:
                    self._invalidate_quality(
                        connection,
                        reason="WORKSPACE_GOVERNANCE_CHANGED",
                    )
                self._insert_audit(
                    connection,
                    workspace,
                    event_type=event_type,
                    detail=event_detail,
                    actor=actor,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        if workspace.status is WorkspaceStatus.REGISTERED:
            self._write_registration_manifest(workspace)

    def add_source_file(
        self,
        workspace: WorkspaceState,
        source_file: SourceFile,
        *,
        expected_revision: int,
        actor: Actor,
    ) -> None:
        """Insert one immutable source row without rewriting existing evidence."""

        database_path = (
            self.workspace_directory(workspace.workspace_id) / "workspace-engine.duckdb"
        )
        if not database_path.is_file():
            raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
        with self._connect(database_path) as connection:
            self._ensure_workspace_database_schema(connection)
            connection.begin()
            try:
                current = connection.execute(
                    "SELECT revision, status FROM workspace_projection_cache"
                ).fetchone()
                if current is None:
                    raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
                if current[0] != expected_revision:
                    raise WorkspaceStateConflictError(
                        "The workspace was modified by another request"
                    )
                if str(current[1]) == WorkspaceStatus.CLOSED.value:
                    raise WorkspaceStateError("Closed workspaces cannot be edited")
                selection_exists = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM source_selection)"
                ).fetchone()
                if selection_exists is None:
                    raise WorkspaceStateError("Source selection state is unavailable")
                if selection_exists[0]:
                    raise WorkspaceStateError(
                        "Source files cannot be changed after table choices are saved"
                    )
                self._update_workspace(connection, workspace)
                self._invalidate_canonical_staging(
                    connection,
                    reason="SOURCE_FILE_ADDED",
                )
                connection.execute(
                    """
                    INSERT INTO source_file VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        source_file.file_id,
                        source_file.display_name,
                        source_file.stored_name,
                        source_file.size_bytes,
                        source_file.sha256,
                        source_file.received_at.isoformat(),
                    ],
                )
                self._insert_audit(
                    connection,
                    workspace,
                    event_type="SOURCE_FILE_ADDED",
                    detail=source_file.display_name,
                    actor=actor,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        if workspace.status is WorkspaceStatus.REGISTERED:
            self._write_registration_manifest(workspace)

    def remove_source_file(
        self,
        workspace: WorkspaceState,
        source_file: SourceFile,
        *,
        expected_revision: int,
        actor: Actor,
    ) -> None:
        """Atomically remove one unfrozen file and its file-scoped evidence."""

        database_path = (
            self.workspace_directory(workspace.workspace_id) / "workspace-engine.duckdb"
        )
        if not database_path.is_file():
            raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
        with self._connect(database_path) as connection:
            self._ensure_workspace_database_schema(connection)
            connection.begin()
            try:
                current = connection.execute(
                    "SELECT revision, status FROM workspace_projection_cache"
                ).fetchone()
                if current is None:
                    raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
                if current[0] != expected_revision:
                    raise WorkspaceStateConflictError(
                        "The workspace was modified by another request"
                    )
                if str(current[1]) == WorkspaceStatus.CLOSED.value:
                    raise WorkspaceStateError("Closed workspaces cannot be edited")
                selection_exists = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM source_selection)"
                ).fetchone()
                if selection_exists is None:
                    raise WorkspaceStateError("Source selection state is unavailable")
                if selection_exists[0]:
                    raise WorkspaceStateError(
                        "Source files cannot be changed after table choices are saved"
                    )
                stored = connection.execute(
                    "SELECT stored_name FROM source_file WHERE file_id = ?",
                    [source_file.file_id],
                ).fetchone()
                if stored is None or str(stored[0]) != source_file.stored_name:
                    raise WorkspaceStateError(
                        "The selected source file is no longer in this workspace"
                    )
                self._update_workspace(connection, workspace)
                connection.execute(
                    "DELETE FROM source_configuration WHERE file_id = ?",
                    [source_file.file_id],
                )
                connection.execute(
                    "DELETE FROM source_catalog WHERE file_id = ?",
                    [source_file.file_id],
                )
                connection.execute(
                    "DELETE FROM source_file WHERE file_id = ?",
                    [source_file.file_id],
                )
                self._insert_audit(
                    connection,
                    workspace,
                    event_type="SOURCE_FILE_REMOVED",
                    detail=source_file.display_name,
                    actor=actor,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        if workspace.status is WorkspaceStatus.REGISTERED:
            self._write_registration_manifest(workspace)

    def update_schema_scope(
        self,
        workspace: WorkspaceState,
        *,
        expected_revision: int,
        actor: Actor,
        relationship_scope: OdooRelationshipScope | None = None,
        schema_catalog: OdooSchemaCatalog | None = None,
        capture_selections: Sequence[OdooCaptureSelection] | None = None,
        verify_relationship_scope: bool = False,
        expected_relationship_scope_content_hash: str | None = None,
        expected_capture_refresh: tuple[str, tuple[str, ...]] | None = None,
        expected_model_catalog_content_hash: str | None = None,
    ) -> None:
        """Atomically replace Odoo scope and optional prepared capture evidence."""

        if capture_selections is not None and (
            schema_catalog is None
            or not verify_relationship_scope
            or expected_model_catalog_content_hash is None
        ):
            raise WorkspaceStateError(
                "Prepared Odoo capture plans require checked schema, scope, "
                "and model evidence"
            )

        database_path = (
            self.workspace_directory(workspace.workspace_id) / "workspace-engine.duckdb"
        )
        if not database_path.is_file():
            raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
        with self._connect(database_path) as connection:
            self._ensure_workspace_database_schema(connection)
            connection.begin()
            try:
                current = connection.execute(
                    """
                    SELECT revision, intended_models
                      FROM workspace_projection_cache
                    """
                ).fetchone()
                if current is None:
                    raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
                if current[0] != expected_revision:
                    raise WorkspaceStateConflictError(
                        "The workspace was modified by another request"
                    )
                if verify_relationship_scope:
                    scope_row = connection.execute(
                        """
                        SELECT revision.content_hash
                          FROM odoo_relationship_scope_current AS current_scope
                          JOIN odoo_relationship_scope_revision AS revision
                            ON revision.scope_id = current_scope.scope_id
                           AND revision.version = current_scope.version
                         WHERE current_scope.singleton_id = 1
                        """
                    ).fetchone()
                    current_scope_hash = (
                        str(scope_row[0]) if scope_row is not None else None
                    )
                    if current_scope_hash != expected_relationship_scope_content_hash:
                        raise WorkspaceStateConflictError(
                            "Odoo relationship decisions changed while capture "
                            "was prepared"
                        )
                if expected_model_catalog_content_hash is not None:
                    model_catalog_row = connection.execute(
                        """
                        SELECT catalog_json
                          FROM odoo_model_catalog
                         WHERE singleton_id = 1
                        """
                    ).fetchone()
                    current_model_catalog_hash = (
                        OdooModelCatalog.from_json(
                            str(model_catalog_row[0])
                        ).content_hash
                        if model_catalog_row is not None
                        else None
                    )
                    if (
                        current_model_catalog_hash
                        != expected_model_catalog_content_hash
                    ):
                        raise WorkspaceStateConflictError(
                            "Odoo model discovery changed while capture was prepared"
                        )
                if expected_capture_refresh is not None:
                    schema_row = connection.execute(
                        "SELECT catalog_json FROM odoo_schema_catalog WHERE singleton_id = 1"
                    ).fetchone()
                    schema_hash = (
                        OdooSchemaCatalog.from_json(str(schema_row[0])).content_hash
                        if schema_row is not None else None
                    )
                    plan_hashes = tuple(str(row[0]) for row in connection.execute(
                        """
                        SELECT revision.content_hash
                          FROM odoo_capture_selection_current AS current_plan
                          JOIN odoo_capture_selection_revision AS revision
                            ON revision.selection_id = current_plan.selection_id
                           AND revision.version = current_plan.version
                         ORDER BY current_plan.model
                        """
                    ).fetchall())
                    if (schema_hash, plan_hashes) != expected_capture_refresh:
                        raise WorkspaceStateConflictError(
                            "Odoo capture choices changed while Impodo refreshed them"
                        )
                if capture_selections is not None:
                    if schema_catalog is None:
                        raise WorkspaceStateError(
                            "Prepared Odoo capture plans require prepared schema evidence"
                        )
                    for selection in capture_selections:
                        try:
                            validate_odoo_capture_selection_reference(
                                selection,
                                schema_catalog,
                            )
                        except OdooSourceCaptureConfigurationError as error:
                            raise WorkspaceStateError(
                                "Prepared Odoo capture plans do not match the "
                                "prepared schema"
                            ) from error
                model_scope_changed = (
                    tuple(json.loads(str(current[1]))) != workspace.intended_models
                )
                self._update_workspace(connection, workspace)
                self._replace_odoo_relationship_scope(
                    connection,
                    relationship_scope,
                )
                if model_scope_changed and schema_catalog is None:
                    connection.execute("DELETE FROM odoo_schema_catalog")
                connection.execute("DELETE FROM odoo_capture_selection_current")
                connection.execute("DELETE FROM odoo_capture_manifest_current")
                connection.execute("DELETE FROM schema_governance_current")
                connection.execute("DELETE FROM mapping_current")
                if schema_catalog is not None:
                    connection.execute(
                        """
                        INSERT OR REPLACE INTO odoo_schema_catalog
                        VALUES (1, ?)
                        """,
                        [schema_catalog.to_json()],
                    )
                if capture_selections is not None:
                    for selection in capture_selections:
                        existing_selection = connection.execute(
                            """
                            SELECT content_hash, model
                              FROM odoo_capture_selection_revision
                             WHERE selection_id = ? AND version = ?
                            """,
                            [selection.selection_id, selection.version],
                        ).fetchone()
                        if existing_selection is None:
                            connection.execute(
                                """
                                INSERT INTO odoo_capture_selection_revision
                                VALUES (?, ?, ?, ?, ?, ?, ?)
                                """,
                                [
                                    selection.selection_id,
                                    selection.version,
                                    selection.content_hash,
                                    selection.model,
                                    selection.created_at.isoformat(),
                                    selection.created_by,
                                    selection.to_json(),
                                ],
                            )
                        elif (
                            str(existing_selection[0]) != selection.content_hash
                            or str(existing_selection[1]) != selection.model
                        ):
                            raise WorkspaceStateConflictError(
                                "An Odoo capture-plan revision changed while "
                                "the complete plan set was prepared"
                            )
                        connection.execute(
                            """
                            INSERT INTO odoo_capture_selection_current
                            VALUES (?, ?, ?)
                            """,
                            [
                                selection.model,
                                selection.selection_id,
                                selection.version,
                            ],
                        )
                    connection.execute("DELETE FROM source_selection")
                    connection.execute("DELETE FROM source_snapshot_current")
                    connection.execute("DELETE FROM derived_entity_plan_current")
                self._invalidate_canonical_staging(
                    connection,
                    reason="SCHEMA_SCOPE_CHANGED",
                )
                capture_detail = (
                    f"{len(capture_selections)} capture plan(s) published; "
                    if capture_selections is not None
                    else ""
                )
                self._insert_audit(
                    connection,
                    workspace,
                    event_type=(
                        "ODOO_CAPTURE_PLAN_PUBLISHED"
                        if capture_selections is not None
                        else (
                            "SCHEMA_SCOPE_UPDATED"
                            if model_scope_changed
                            else "ODOO_RELATIONSHIP_SCOPE_UPDATED"
                        )
                    ),
                    detail=(
                        f"{len(workspace.intended_models)} permitted model(s); "
                        f"{len(relationship_scope.decisions) if relationship_scope else 0} "
                        "relationship decision(s); "
                        f"{'prepared schema published; ' if schema_catalog else ''}"
                        f"{capture_detail}"
                        "active capture and mapping "
                        "evidence invalidated"
                    ),
                    actor=actor,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        if workspace.status is WorkspaceStatus.REGISTERED:
            self._write_registration_manifest(workspace)

    @staticmethod
    def _replace_odoo_relationship_scope(
        connection: duckdb.DuckDBPyConnection,
        relationship_scope: OdooRelationshipScope | None,
    ) -> None:
        """Append one scope revision and advance its singleton pointer."""

        current = connection.execute(
            """
            SELECT scope_id, version
              FROM odoo_relationship_scope_current
             WHERE singleton_id = 1
            """
        ).fetchone()
        if relationship_scope is None:
            connection.execute("DELETE FROM odoo_relationship_scope_current")
            return
        if current == (relationship_scope.scope_id, relationship_scope.version):
            return
        expected_version = int(current[1]) + 1 if current else 1
        expected_id = str(current[0]) if current else relationship_scope.scope_id
        if (
            relationship_scope.scope_id != expected_id
            or relationship_scope.version != expected_version
        ):
            raise WorkspaceStateConflictError(
                "Odoo relationship decisions were modified by another request"
            )
        connection.execute(
            """
            INSERT INTO odoo_relationship_scope_revision
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                relationship_scope.scope_id,
                relationship_scope.version,
                relationship_scope.content_hash,
                relationship_scope.recorded_at.isoformat(),
                relationship_scope.recorded_by,
                relationship_scope.to_json(),
            ],
        )
        connection.execute(
            """
            INSERT OR REPLACE INTO odoo_relationship_scope_current
            VALUES (1, ?, ?)
            """,
            [relationship_scope.scope_id, relationship_scope.version],
        )

    def synchronize_registration_artifacts(self, workspace_id: str) -> None:
        """Refresh registry and manifest after another repository updates status."""

        workspace = self.get(workspace_id)
        if workspace.status is WorkspaceStatus.REGISTERED:
            self._write_registration_manifest(workspace)

    def get_odoo_company_binding(self, workspace_id: str, binding_hash: str) -> OdooCompanySelection:
        """Read one immutable, hash-verified choice from its protected owner."""
        path = self.workspace_directory(workspace_id) / "workspace-engine.duckdb"
        with self._connect(path) as connection:
            self._ensure_workspace_database_schema(connection)
            row = connection.execute("SELECT selection_json FROM odoo_company_binding WHERE binding_hash = ?", [binding_hash]).fetchone()
        if row is None:
            raise WorkspaceStateError("The selected Odoo company evidence is missing")
        try:
            selection = OdooCompanySelection.from_json(str(row[0]))
        except (ValueError, TypeError) as error:
            raise WorkspaceStateError("The selected Odoo company evidence is invalid") from error
        if selection.binding_hash != binding_hash:
            raise WorkspaceStateError("The selected Odoo company evidence changed")
        return selection

    def _get_workspace_unresolved(
        self, workspace_id: str, *, include_source_files: bool = True,
    ) -> WorkspaceState:
        """Read engine state, omitting files when the canonical owner supplies them."""

        database_path = (
            self.workspace_directory(workspace_id) / "workspace-engine.duckdb"
        )
        if not database_path.is_file():
            raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
        with self._connect(database_path) as connection:
            row = connection.execute(
                "SELECT * FROM workspace_projection_cache"
            ).fetchone()
            if row is None:
                raise WorkspaceStateNotFoundError("MigrationWorkspace not found")
            columns = [item[0] for item in connection.description]
            source_rows = connection.execute(
                """
                SELECT file_id, display_name, stored_name, size_bytes, sha256,
                       received_at
                  FROM source_file
                 ORDER BY received_at, file_id
                """
            ).fetchall() if include_source_files else []
        return decode_workspace_state(
            dict(zip(columns, row, strict=True)),
            source_rows,
            workspace_id=workspace_id,
        )

    def _insert_workspace(
        self,
        connection: duckdb.DuckDBPyConnection,
        workspace: WorkspaceState,
    ) -> None:
        connection.execute(
            f"INSERT INTO workspace_projection_cache VALUES "
            f"({', '.join('?' for _ in range(32))})",
            _workspace_values(workspace),
        )
        save_transfer_navigation(connection, workspace)

    def _update_workspace(
        self,
        connection: duckdb.DuckDBPyConnection,
        workspace: WorkspaceState,
    ) -> None:
        connection.execute(
            """
            UPDATE workspace_projection_cache SET
                name = ?,
                source_system = ?,
                source_mode = ?,
                data_classification = ?,
                retention_days = ?,
                odoo_connection_mode = ?,
                odoo_base_url = ?,
                odoo_database = ?,
                intended_applications = ?,
                intended_models = ?,
                status = ?,
                revision = ?,
                created_at = ?,
                updated_at = ?,
                registered_at = ?,
                mapping_version = ?,
                current_run_id = ?,
                approval_status = ?,
                destination_odoo_connection_mode = ?,
                destination_odoo_base_url = ?,
                destination_odoo_database = ?,
                destination_verified_target_hash = ?,
                destination_verified_credential_binding_hash = ?,
                destination_verified_read_principal_hash = ?,
                destination_verified_odoo_version = ?,
                destination_verified_at = ?,
                destination_match_plan_json = ?,
                transfer_order_plan_json = ?,
                transfer_review_package_json = ?,
                transfer_review_approval_json = ?,
                transfer_preflight_report_json = ?
            WHERE singleton_id = 1
            """,
            _workspace_values(workspace)[1:],
        )
        save_transfer_navigation(connection, workspace)

    def _write_registration_manifest(self, workspace: WorkspaceState) -> Path:
        payload = {
            "contract_version": 6,
            "workspace": {
                "workspace_id": workspace.workspace_id,
                "name": workspace.name,
                "source_system": workspace.source_system,
                "source_mode": workspace.source_mode.value,
                "data_classification": workspace.data_classification.value,
                "retention_days": workspace.retention_days,
                "odoo_connection_mode": (
                    workspace.odoo_connection_mode.value
                    if workspace.odoo_connection_mode
                    else None
                ),
                "odoo_base_url": workspace.odoo_base_url,
                "odoo_database": workspace.odoo_database,
                "intended_applications": list(workspace.intended_applications),
                "intended_models": list(workspace.intended_models),
                "status": workspace.status.value,
                "revision": workspace.revision,
                "created_at": workspace.created_at.isoformat(),
                "registered_at": (
                    workspace.registered_at.isoformat()
                    if workspace.registered_at
                    else None
                ),
                "mapping_version": workspace.mapping_version,
                "current_run_id": workspace.current_run_id,
                "approval_status": workspace.approval_status.value,
            },
            "source_files": [
                {
                    "file_id": source_file.file_id,
                    "display_name": source_file.display_name,
                    "stored_name": source_file.stored_name,
                    "size_bytes": source_file.size_bytes,
                    "sha256": source_file.sha256,
                    "received_at": source_file.received_at.isoformat(),
                }
                for source_file in workspace.source_files
            ],
        }
        audit_dir = self.workspace_directory(workspace.workspace_id) / "audit"
        target = audit_dir / (f"workspace-registration-r{workspace.revision}.json")
        partial = target.with_suffix(".json.partial")
        encoded = (
            json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")
        partial.write_bytes(encoded)
        partial.replace(target)
        return target
