"""Persist saved Odoo configurations and complete data references in the registry.

Each command owns one bounded registry connection and transaction. Immutable
configuration and data rows retain their hashes; only the definition's current
pointers advance. Actual model values remain under DataVersion ownership.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, fields, replace
from datetime import datetime
from uuid import uuid4

import duckdb

from impodo.application.data_version.company_acceptance_receipt import (
    MULTI_COMPANY_ACCEPTED_SOURCE_MESSAGE,
    CompanySourceAcceptanceReceipt,
)
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBindingRole,
    OdooDatabaseGenerationConflict,
)
from impodo.domain.odoo_saved_cleanup import (
    SavedOdooCleanupPlan,
    SavedOdooCleanupPreview,
    SavedOdooRetiredCleanupContext,
)
from impodo.domain.odoo_saved_company_data import (
    SavedOdooCompanyConfiguration,
    SavedOdooCompanyDataVersion,
    SavedOdooCompanySetWorkflowError,
    require_singleton_saved_definition,
)
from impodo.domain.odoo_saved_data import (
    SAVED_ODOO_COMPANY_SET_KIND,
    SavedOdooCaptureOperation,
    SavedOdooDataDefinition,
    SavedOdooDataVersion,
    SavedOdooRestoreBinding,
    SavedOdooRestoreProfile,
    SavedOdooSetSummary,
)
from impodo.domain.odoo_saved_data_retention import (
    MAX_RETENTION_RUN_DETAILS,
    SavedOdooReadHolder,
    SavedOdooReadUseEvidence,
    SavedOdooReadUseRecovery,
    SavedOdooRetentionReferences,
    SavedOdooRetirementBlocker,
    SavedOdooRunReference,
    SavedOdooVersionRetiredError,
    SavedOdooVersionRetirement,
    SavedOdooVersionUse,
    SavedOdooVersionUseKind,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    MigrationNotFoundError,
    MigrationOperationReplayError,
    MigrationStorageCompatibilityError,
    require_hash,
    require_revision,
    require_uuid,
    utc_now,
)
from impodo.domain.run.models import MigrationRunState
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import Actor, ActorIdentity
from impodo.domain.workspace.models import MigrationWorkspace, MigrationWorkspaceState

from .foundation_record_codecs import FoundationRecordCodecs
from .migration_foundation_database import MigrationFoundationDatabase
from .odoo_database_binding_repository import DuckDbOdooDatabaseBindingRepository
from .saved_odoo_archive_use import (
    comparison_release_guard,
    insert_read_holder,
    list_active_read_uses,
    read_use_evidence,
    record_read_use_recovery,
)
from .saved_odoo_cleanup_plan import cleanup_plan_for_operation, insert_cleanup_plan
from .saved_odoo_version_retirement import (
    insert_saved_version_retirement,
    lock_saved_data_version_admission,
    read_retirement_references,
    require_retirement_references_clear,
    retirement_for_operation,
)
from .schema.migration_registry import ensure_migration_registry_schema

_DEFINITION_COLUMNS = (
    "saved_data_id, project_id, revision, configuration_revision, "
    "latest_version, definition_json, content_hash"
)
_VERSION_COLUMNS = (
    "version_json, content_hash, project_id, saved_data_id, version_number, "
    "configuration_revision, workspace_id, data_version_id, operation_id"
)

_VERSION_RETIRED = (
    "EXISTS(SELECT 1 FROM saved_odoo_version_retirement t "
    "WHERE t.saved_data_id = saved_odoo_data_version.saved_data_id "
    "AND t.version_number = saved_odoo_data_version.version_number)"
)


class DuckDbSavedOdooDataRepository:
    """Retain reusable source definitions and their immutable captured versions."""

    def __init__(self, database: MigrationFoundationDatabase) -> None:
        self.database = database

    @contextmanager
    def _connect(self, *, write: bool = False) -> Iterator[duckdb.DuckDBPyConnection]:
        with self.database.connect(self.database.registry_path) as connection:
            ensure_migration_registry_schema(connection, self.database.registry_path)
            if write:
                connection.begin()
            try:
                yield connection
            except Exception as error:
                if write:
                    connection.rollback()
                if isinstance(
                    error, (duckdb.TransactionException, duckdb.ConstraintException)
                ):
                    raise MigrationConflictError(
                        "Saved Odoo data changed; reload before retrying"
                    ) from error
                raise
            if write:
                try:
                    connection.commit()
                except (duckdb.TransactionException, duckdb.ConstraintException) as error:
                    # DuckDB already aborts a conflicting COMMIT. A second
                    # rollback would hide the original recoverable conflict.
                    raise MigrationConflictError(
                        "Saved Odoo data changed; reload before retrying"
                    ) from error
                except Exception:
                    connection.rollback()
                    raise

    def create_definition(
        self,
        definition: SavedOdooDataDefinition,
        *,
        source_binding_hash: str | None,
    ) -> SavedOdooDataDefinition:
        """Create initial capture meaning; an exact replay returns its existing row."""

        require_singleton_saved_definition(definition)

        if source_binding_hash is not None:
            require_hash(source_binding_hash, "source_binding_hash")
        if (
            definition.revision != 1
            or definition.configuration_revision != 1
            or definition.latest_version is not None
        ):
            raise MigrationFoundationError(
                "A saved configuration must start at revision 1"
            )
        with self._connect(write=True) as connection:
            existing = connection.execute(
                f"SELECT {_DEFINITION_COLUMNS} FROM saved_odoo_data_definition WHERE saved_data_id = ?",
                [definition.saved_data_id],
            ).fetchone()
            if existing is not None:
                current = self._definition(existing)
                initial = connection.execute(
                    """SELECT definition_json, content_hash
                       FROM saved_odoo_data_configuration
                       WHERE saved_data_id = ? AND configuration_revision = 1""",
                    [definition.saved_data_id],
                ).fetchone()
                if initial is None:
                    raise self._corruption()
                created = self._decode_definition(str(initial[0]), str(initial[1]))
                if created != definition:
                    raise MigrationOperationReplayError(
                        "Saved configuration identity is already used"
                    )
                if (
                    source_binding_hash is not None
                    and self._source_binding(connection, definition.saved_data_id, 1)
                    != source_binding_hash
                ):
                    raise MigrationOperationReplayError(
                        "Saved configuration source review differs; rebind its source"
                    )
                return current
            self._workspace(
                connection, definition.project_id, definition.source_workspace_id, admit=True
            )
            self._insert_definition(connection, definition)
            self._insert_source_binding(connection, definition, source_binding_hash)
        return definition

    def get_definition(
        self, project_id: str, saved_data_id: str
    ) -> SavedOdooDataDefinition:
        """Read one definition inside the exact requested Project."""

        self._identifiers(project_id, saved_data_id)
        with self._connect() as connection:
            return self._get_definition(connection, project_id, saved_data_id)

    def list_definitions(
        self, project_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[SavedOdooDataDefinition, ...]:
        """List a bounded page without opening workspaces or captured artifacts."""

        require_uuid(project_id, "project_id")
        self._page(limit, offset)
        with self._connect() as connection:
            rows = connection.execute(
                f"""SELECT {_DEFINITION_COLUMNS} FROM saved_odoo_data_definition
                    WHERE project_id = ? ORDER BY saved_data_id LIMIT ? OFFSET ?""",
                [project_id, limit, offset],
            ).fetchall()
        return tuple(self._definition(row) for row in rows)

    def list_set_summaries(
        self, project_id: str, *, limit: int
    ) -> tuple[SavedOdooSetSummary, ...]:
        """Read configurations and their current capture together in the registry."""

        require_uuid(project_id, "project_id")
        self._page(limit, 0)
        with self.database.connect(self.database.registry_path) as connection:
            # Startup admits the registry. A project with no saved set has no
            # saved-data payload to read or validate on its landing page.
            try:
                present = connection.execute(
                    "SELECT 1 FROM saved_odoo_data_definition WHERE project_id = ? LIMIT 1",
                    [project_id],
                ).fetchone()
            except (duckdb.CatalogException, duckdb.BinderException):
                # Use normal schema admission for an older or damaged registry.
                pass
            else:
                if present is None:
                    return ()
            ensure_migration_registry_schema(connection, self.database.registry_path)
            rows = connection.execute(
                f"""WITH chosen AS (
                        SELECT {_DEFINITION_COLUMNS} FROM saved_odoo_data_definition
                        WHERE project_id = ? ORDER BY saved_data_id LIMIT ?
                    )
                    SELECT d.*, v.version_json, v.content_hash FROM chosen AS d
                    LEFT JOIN saved_odoo_data_version AS v
                      ON v.project_id = d.project_id AND v.saved_data_id = d.saved_data_id
                      AND v.version_number = d.latest_version
                    ORDER BY d.saved_data_id""",
                [project_id, limit],
            ).fetchall()
        summaries = []
        for *definition_columns, encoded_version, version_hash in rows:
            definition = self._definition(tuple(definition_columns))
            captured_at = None
            if definition.latest_version is not None:
                if encoded_version is None:
                    raise self._corruption()
                version = self._decode_retained_version(str(encoded_version), str(version_hash))
                if isinstance(version, SavedOdooCompanyDataVersion):
                    version.require_definition(definition)
                else:
                    require_singleton_saved_definition(definition)
                if (version.project_id, version.saved_data_id, version.version_number) != (
                    project_id, definition.saved_data_id, definition.latest_version
                ):
                    raise self._corruption()
                captured_at = version.captured_at
            summaries.append(
                SavedOdooSetSummary(
                    definition.saved_data_id, definition.label,
                    definition.latest_version, captured_at,
                    definition.source_workspace_id, definition.source_target_hash,
                    definition.source_company_hash,
                    "imported_package_hash" in json.loads(definition.config_json),
                    definition.company_set_count,
                )
            )
        return tuple(summaries)

    def internal_capture_workspaces(
        self, project_id: str, workspace_ids: tuple[str, ...]
    ) -> frozenset[str]:
        """Find archive sources and capture successors among this page's workspace IDs."""

        require_uuid(project_id, "project_id")
        if not workspace_ids:
            return frozenset()
        with self._connect() as connection:
            rows = connection.execute(
                """WITH candidates AS (SELECT unnest(?::VARCHAR[]) AS workspace_id)
                   SELECT v.workspace_id FROM saved_odoo_data_version v
                   JOIN candidates USING (workspace_id)
                   JOIN saved_odoo_data_configuration cfg
                     ON v.saved_data_id = cfg.saved_data_id AND cfg.configuration_revision = 1
                   WHERE v.project_id = ? AND v.version_number = 1
                     AND json_extract_string(json_extract_string(cfg.definition_json, '$.config_json'),
                                             '$.imported_package_hash') IS NOT NULL
                   UNION
                   SELECT o.workspace_id FROM saved_odoo_capture_operation o
                   JOIN candidates USING (workspace_id)
                   JOIN saved_odoo_data_configuration cfg
                     ON o.saved_data_id = cfg.saved_data_id
                     AND o.configuration_revision = cfg.configuration_revision
                   WHERE o.project_id = ?
                     AND o.workspace_id <> json_extract_string(cfg.definition_json, '$.source_workspace_id')""",
                [workspace_ids, project_id, project_id],
            ).fetchall()
        return frozenset(str(row[0]) for row in rows)

    def save_definition(
        self,
        definition: SavedOdooDataDefinition,
        *,
        expected_revision: int,
        source_binding_hash: str | None,
    ) -> SavedOdooDataDefinition:
        """Append configuration meaning with an optimistic current-pointer update."""

        require_singleton_saved_definition(definition)

        require_revision(expected_revision)
        if source_binding_hash is not None:
            require_hash(source_binding_hash, "source_binding_hash")
        if definition.revision != expected_revision:
            raise MigrationConflictError("Saved configuration revision is stale")
        with self._connect(write=True) as connection:
            current = self._get_definition(
                connection, definition.project_id, definition.saved_data_id
            )
            if current.revision != expected_revision:
                raise MigrationConflictError("Saved configuration revision is stale")
            immutable = (
                "project_id",
                "source_target_hash",
                "source_company_hash",
                "odoo_major",
                "created_at",
            )
            if any(
                getattr(current, name) != getattr(definition, name)
                for name in immutable
            ):
                raise MigrationFoundationError(
                    "A different source needs a separate saved configuration"
                )
            if (
                current.latest_version != definition.latest_version
                or current.configuration_revision != definition.configuration_revision
            ):
                raise MigrationConflictError("Saved configuration pointers changed")
            self._workspace(
                connection, definition.project_id, definition.source_workspace_id, admit=True
            )
            if (
                current.label == definition.label
                and current.config_json == definition.config_json
                and current.source_workspace_id == definition.source_workspace_id
            ):
                return current
            updated = replace(
                definition,
                revision=expected_revision + 1,
                configuration_revision=current.configuration_revision + 1,
            )
            self._insert_configuration(connection, updated)
            self._insert_source_binding(connection, updated, source_binding_hash)
            self._update_definition(connection, updated, expected_revision)
        return updated

    def rebind_source_definition(
        self,
        definition: SavedOdooDataDefinition,
        *,
        expected_revision: int,
        source_binding_hash: str,
    ) -> SavedOdooDataDefinition:
        """Accept reviewed replacement source meaning without moving saved data."""

        require_singleton_saved_definition(definition)

        require_revision(expected_revision)
        require_hash(source_binding_hash, "source_binding_hash")
        if definition.revision != expected_revision:
            raise MigrationConflictError("Saved configuration revision is stale")
        with self._connect(write=True) as connection:
            current = self._get_definition(
                connection, definition.project_id, definition.saved_data_id
            )
            if current.revision != expected_revision:
                raise MigrationConflictError("Saved configuration revision is stale")
            if any(
                getattr(current, name) != getattr(definition, name)
                for name in (
                    "project_id",
                    "source_target_hash",
                    "odoo_major",
                    "created_at",
                )
            ):
                raise MigrationFoundationError(
                    "Source rebind must keep the same database and Odoo major"
                )
            if (
                current.latest_version != definition.latest_version
                or current.configuration_revision != definition.configuration_revision
            ):
                raise MigrationConflictError("Saved configuration pointers changed")
            if current.source_workspace_id == definition.source_workspace_id:
                raise MigrationFoundationError(
                    "Review the replacement source in a fresh workspace before rebinding"
                )
            self._workspace(
                connection, definition.project_id, definition.source_workspace_id, admit=True
            )
            updated = replace(
                definition,
                revision=expected_revision + 1,
                configuration_revision=current.configuration_revision + 1,
            )
            self._insert_configuration(connection, updated)
            self._insert_source_binding(connection, updated, source_binding_hash)
            self._update_definition(connection, updated, expected_revision)
        return updated

    def get_configuration_source_binding(
        self, project_id: str, saved_data_id: str, configuration_revision: int
    ) -> str | None:
        """Read exact source-generation review without rewriting version JSON."""

        self._identifiers(project_id, saved_data_id)
        require_revision(configuration_revision, "configuration_revision")
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            return self._source_binding(
                connection, saved_data_id, configuration_revision
            )

    @staticmethod
    def _source_binding(
        connection: duckdb.DuckDBPyConnection,
        saved_data_id: str,
        configuration_revision: int,
    ) -> str | None:
        row = connection.execute(
            """SELECT source_binding_hash FROM saved_odoo_source_binding
               WHERE saved_data_id = ? AND configuration_revision = ?""",
            [saved_data_id, configuration_revision],
        ).fetchone()
        return require_hash(str(row[0]), "source_binding_hash") if row else None

    @staticmethod
    def _insert_source_binding(
        connection: duckdb.DuckDBPyConnection,
        definition: SavedOdooDataDefinition,
        source_binding_hash: str | None,
    ) -> None:
        if source_binding_hash is not None:
            reviewed = connection.execute(
                """SELECT 1 FROM odoo_workspace_database_binding b
                   JOIN odoo_database_generation_current c
                     ON c.organization_id = b.organization_id
                    AND c.scope_hash = b.scope_hash
                    AND c.generation_hash = b.generation_hash
                   WHERE b.content_hash = ? AND b.project_id = ?
                     AND b.workspace_id = ? AND b.role = 'SOURCE'""",
                [
                    source_binding_hash,
                    definition.project_id,
                    definition.source_workspace_id,
                ],
            ).fetchone()
            if reviewed is None:
                raise MigrationConflictError(
                    "The source database generation changed before saving its review; review and rebind the source again"
                )
            DuckDbSavedOdooDataRepository._insert_verified_source_binding(
                connection, definition, source_binding_hash
            )

    @staticmethod
    def _insert_verified_source_binding(
        connection: duckdb.DuckDBPyConnection,
        definition: SavedOdooDataDefinition,
        source_binding_hash: str,
    ) -> None:
        """Write the common binding reference after its transaction checked authority."""
        connection.execute(
            "INSERT INTO saved_odoo_source_binding VALUES (?, ?, ?)",
            [
                definition.saved_data_id,
                definition.configuration_revision,
                source_binding_hash,
            ],
        )

    def get_configuration(
        self, project_id: str, saved_data_id: str, configuration_revision: int
    ) -> SavedOdooDataDefinition:
        """Read immutable capture meaning independently of its current version."""

        self._identifiers(project_id, saved_data_id)
        require_revision(configuration_revision, "configuration_revision")
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            row = connection.execute(
                """SELECT definition_json, content_hash FROM saved_odoo_data_configuration
                   WHERE saved_data_id = ? AND configuration_revision = ?""",
                [saved_data_id, configuration_revision],
            ).fetchone()
            if row is None:
                raise MigrationNotFoundError(
                    "Saved configuration revision was not found"
                )
            definition = self._decode_definition(str(row[0]), str(row[1]))
            if (
                definition.saved_data_id != saved_data_id
                or definition.project_id != project_id
                or definition.configuration_revision != configuration_revision
            ):
                raise self._corruption()
            return definition

    def list_versions(
        self, project_id: str, saved_data_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[SavedOdooDataVersion, ...]:
        """Read one bounded version page under its owning saved configuration."""

        self._identifiers(project_id, saved_data_id)
        self._page(limit, offset)
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            rows = connection.execute(
                f"""SELECT {_VERSION_COLUMNS} FROM saved_odoo_data_version
                    WHERE project_id = ? AND saved_data_id = ? AND NOT {_VERSION_RETIRED}
                    ORDER BY version_number DESC LIMIT ? OFFSET ?""",
                [project_id, saved_data_id, limit, offset],
            ).fetchall()
        versions = tuple(self._version(row) for row in rows)
        if any(
            item.project_id != project_id or item.saved_data_id != saved_data_id
            for item in versions
        ):
            raise self._corruption()
        return versions

    def get_version(
        self, project_id: str, saved_data_id: str, version_number: int
    ) -> SavedOdooDataVersion:
        """Read one hash-checked immutable complete data version."""

        self._identifiers(project_id, saved_data_id)
        require_revision(version_number, "version_number")
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            return self._get_version(
                connection, project_id, saved_data_id, version_number
            )

    def acquire_version_uses(
        self, versions: tuple[SavedOdooDataVersion | SavedOdooCompanyDataVersion, ...], *,
        kind: SavedOdooVersionUseKind, actor: ActorIdentity,
        read_holder: SavedOdooReadHolder | None = None,
    ) -> tuple[SavedOdooVersionUse, ...]:
        """Admit new independent readers before any protected artifact use.

        The existing DataVersion conflict lock serializes the claim with
        retirement. No connection or transaction survives admission. Adjacent
        versions are claimed atomically, never with partial success.
        """
        identities = {(version.project_id, version.saved_data_id) for version in versions}
        if (
            not 1 <= len(versions) <= 2 or len(identities) != 1
            or len({version.version_number for version in versions}) != len(versions)
            or len({type(version) for version in versions}) != 1
        ):
            raise MigrationConflictError("Choose one or two distinct versions in the same saved set")
        project_id, saved_data_id = identities.pop()
        self._identifiers(project_id, saved_data_id)
        kind = SavedOdooVersionUseKind(kind)
        if read_holder is not None and (
            (kind is SavedOdooVersionUseKind.COMPARISON and (
                len(versions) != 2 or abs(versions[0].version_number - versions[1].version_number) != 1
            ))
            or (kind is not SavedOdooVersionUseKind.COMPARISON and len(versions) != 1)
        ):
            raise MigrationConflictError("A local holder must protect the complete saved-data read group")
        company_set = isinstance(versions[0], SavedOdooCompanyDataVersion)
        if company_set and (
            kind is SavedOdooVersionUseKind.RESTORE
            or (kind is SavedOdooVersionUseKind.ARCHIVE and len(versions) != 1)
        ):
            raise SavedOdooCompanySetWorkflowError()
        with self._connect(write=True) as connection:
            definition = (
                self._get_retained_definition(connection, project_id, saved_data_id)
                if company_set else self._get_definition(connection, project_id, saved_data_id)
            )
            for version in sorted(versions, key=lambda item: (item.data_version_id, item.version_number)):
                if isinstance(version, SavedOdooCompanyDataVersion):
                    self._admit_company_version_use(connection, definition, version)
                    continue
                current = self._get_version(connection, project_id, saved_data_id, version.version_number)
                if current != version:
                    raise MigrationConflictError("Saved version changed; reload before reading")
                self._workspace(
                    connection, project_id, version.workspace_id,
                    data_version_id=version.data_version_id, frozen=True, admit=True,
                )
            now = utc_now()
            claims = tuple(
                SavedOdooVersionUse.for_version(
                    version, use_id=str(uuid4()), actor=actor, kind=kind, acquired_at=now,
                )
                for version in versions
            )
            for claim in claims:
                connection.execute(
                    """INSERT INTO saved_odoo_version_use VALUES (?, ?, ?, ?, ?, ?, ?, NULL)""",
                    [claim.use_id, claim.project_id, claim.saved_data_id, claim.version_number,
                     claim.data_version_id, canonical_json(asdict(claim)), claim.content_hash],
                )
            if read_holder is not None:
                insert_read_holder(connection, claims, read_holder)
        return claims

    def _admit_company_version_use(
        self, connection: duckdb.DuckDBPyConnection,
        definition: SavedOdooDataDefinition, version: SavedOdooCompanyDataVersion,
    ) -> None:
        """Pin the exact group variant without using singleton admission."""
        row = connection.execute(
            f"SELECT {_VERSION_COLUMNS}, {_VERSION_RETIRED} FROM saved_odoo_data_version WHERE project_id = ? AND saved_data_id = ? AND version_number = ?",
            [version.project_id, version.saved_data_id, version.version_number],
        ).fetchone()
        if row is None:
            raise MigrationNotFoundError("Saved Odoo data version was not found")
        _, current = self._company_pair(
            connection, version.project_id, version.saved_data_id, row, definition=definition,
        )
        if current != version:
            raise MigrationConflictError("Saved version changed; reload before reading")
        # The native group reader authenticates the full acceptance and protected
        # bytes after admission. The same short transaction must fence the
        # exact committed, frozen group root and immutable workspace ownership.
        owner = connection.execute(
            """SELECT d.frozen_at FROM data_version d
               JOIN migration_workspace w ON w.data_version_id = d.data_version_id
               WHERE d.data_version_id = ? AND d.project_id = ?
                 AND d.state = 'FROZEN' AND d.optimistic_revision = ?
                 AND d.source_package_hash = ?
                 AND w.workspace_id = ? AND w.project_id = d.project_id
                 AND EXISTS (
                     SELECT 1 FROM project_operation_intent i
                     WHERE i.owner_id = d.data_version_id AND i.project_id = d.project_id
                       AND i.owner_kind = 'DATA_VERSION' AND i.kind = 'DATA_VERSION_FREEZE'
                       AND i.request_hash = ? AND i.expected_revision = ?
                       AND i.state = 'COMMITTED' AND i.stage = 'SOURCE_PACKAGE_FROZEN'
                       AND i.last_error = ''
                 )""",
            [
                version.data_version_id, version.project_id, version.data_version_revision,
                version.source_package_hash, version.workspace_id,
                version.acceptance_request_hash, version.data_version_revision - 1,
            ],
        ).fetchone()
        if (
            owner is None or owner[0] is None
            or datetime.fromisoformat(str(owner[0])) != version.captured_at
        ):
            raise MigrationConflictError("Accepted company capture changed before reading")
        lock_saved_data_version_admission(connection, version.data_version_id)

    def release_version_uses(
        self, claims: tuple[SavedOdooVersionUse, ...], *, actor: ActorIdentity,
    ) -> None:
        """Release only exact admitted claims; repeating release is idempotent.

        The immutable receipt survives release. An unrelated or altered
        receipt cannot release a holder, and reacquisition always needs a new
        identity. Interrupted claims do not expire by elapsed time.
        """
        if (
            not 1 <= len(claims) <= 2
            or len({claim.use_id for claim in claims}) != len(claims)
            or any(
                (claim.actor.issuer, claim.actor.subject_id) != (actor.issuer, actor.subject_id)
                for claim in claims
            )
        ):
            raise MigrationConflictError("Saved version usage belongs to another operation or actor")
        with self._connect(write=True) as connection:
            released_at = max(utc_now(), max(claim.acquired_at for claim in claims)).isoformat()
            for claim in sorted(claims, key=lambda item: item.use_id):
                holder_guard, holder_parameters = comparison_release_guard(claim, claims)
                row = connection.execute(
                    f"""UPDATE saved_odoo_version_use
                       SET released_at = coalesce(released_at, ?)
                       WHERE use_id = ? AND project_id = ? AND saved_data_id = ?
                         AND version_number = ? AND data_version_id = ?
                         AND claim_json = ? AND content_hash = ?
                         {holder_guard}
                       RETURNING use_id""",
                    [
                        released_at,
                        claim.use_id, claim.project_id, claim.saved_data_id, claim.version_number,
                        claim.data_version_id, canonical_json(asdict(claim)), claim.content_hash,
                        *holder_parameters,
                    ],
                ).fetchone()
                if row is None:
                    raise MigrationConflictError("The exact saved version usage could not be released")

    def list_read_uses(
        self, project_id: str, saved_data_id: str, version_number: int,
        *, limit: int = 50, offset: int = 0,
    ) -> tuple[SavedOdooReadUseEvidence, ...]:
        """Read only active saved-data claims, including older unproved claims."""
        self._identifiers(project_id, saved_data_id)
        require_revision(version_number, "version_number")
        self._page(limit, offset)
        with self._connect() as connection:
            return list_active_read_uses(connection, project_id, saved_data_id, version_number, limit=limit, offset=offset)

    def get_read_use(
        self, project_id: str, saved_data_id: str, version_number: int, use_id: str,
    ) -> tuple[SavedOdooReadUseEvidence, object | None, SavedOdooReadUseRecovery | None]:
        """Open the exact immutable proof for a saved-data read."""
        self._identifiers(project_id, saved_data_id)
        require_revision(version_number, "version_number")
        require_uuid(use_id, "use_id")
        with self._connect() as connection:
            return read_use_evidence(connection, project_id, saved_data_id, version_number, use_id)

    def recover_read_use(
        self, evidence: SavedOdooReadUseEvidence, *, actor: ActorIdentity,
    ) -> SavedOdooReadUseRecovery:
        """Commit the exact recovery while its application caller holds OS proof."""
        with self._connect(write=True) as connection:
            return record_read_use_recovery(connection, evidence, actor=actor)

    def list_retired_versions(
        self, project_id: str, saved_data_id: str, *, limit: int = 100, offset: int = 0,
    ) -> tuple[int, ...]:
        """Show a bounded page of retired numbers, never reopen their data."""
        self._identifiers(project_id, saved_data_id)
        self._page(limit, offset)
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            return tuple(
                int(row[0]) for row in connection.execute(
                    """SELECT version_number FROM saved_odoo_version_retirement
                       WHERE project_id = ? AND saved_data_id = ?
                       ORDER BY version_number DESC LIMIT ? OFFSET ?""",
                    [project_id, saved_data_id, limit, offset],
                ).fetchall()
            )

    def retired_cleanup_context(
        self, project_id: str, saved_data_id: str, version_number: int,
    ) -> SavedOdooRetiredCleanupContext:
        """Read only reviewed retired metadata under a consistent registry snapshot."""
        self._identifiers(project_id, saved_data_id)
        require_revision(version_number, "version_number")
        with self._connect() as connection:
            connection.begin()
            try:
                return self._retired_cleanup_context(
                    connection, project_id, saved_data_id, version_number,
                )
            finally:
                connection.rollback()

    def _retired_cleanup_context(
        self, connection: duckdb.DuckDBPyConnection,
        project_id: str, saved_data_id: str, version_number: int, *, fence: bool = False,
    ) -> SavedOdooRetiredCleanupContext:
        definition = self._get_definition(connection, project_id, saved_data_id)
        row = connection.execute(
            f"""SELECT {_VERSION_COLUMNS},
                     (SELECT t.operation_id FROM saved_odoo_version_retirement t
                      WHERE t.saved_data_id = saved_odoo_data_version.saved_data_id
                        AND t.version_number = saved_odoo_data_version.version_number)
                 FROM saved_odoo_data_version
                 WHERE project_id = ? AND saved_data_id = ? AND version_number = ?""",
            [project_id, saved_data_id, version_number],
        ).fetchone()
        if row is None or row[-1] is None:
            raise MigrationConflictError("Only a previously retired saved version can be reviewed")
        version = self._version(row[:-1])
        receipt = retirement_for_operation(
            connection, str(row[-1]), expected_workspace_id=version.workspace_id,
        )
        if (
            receipt is None
            or (version.project_id, version.saved_data_id, version.version_number)
            != (project_id, saved_data_id, version_number)
            or receipt.version_hash != version.content_hash
            or receipt.expected_revision >= definition.revision
        ):
            raise self._corruption()
        if definition.latest_version is None or version_number >= definition.latest_version:
            raise MigrationConflictError("Keep the latest complete saved version available")
        self._get_version(connection, project_id, saved_data_id, definition.latest_version)
        # A dry-run may inspect the immutable metadata of a retired root but
        # must never reopen ordinary admission or permit source-row access.
        owner = connection.execute(
            """SELECT d.optimistic_revision, d.source_package_hash
               FROM data_version d JOIN migration_workspace w
                    ON w.data_version_id = d.data_version_id AND w.project_id = d.project_id
               WHERE d.data_version_id = ? AND d.project_id = ? AND w.workspace_id = ?
                 AND d.state = 'FROZEN' AND w.state = 'CLOSED'""",
            [version.data_version_id, project_id, version.workspace_id],
        ).fetchone()
        if owner is None or owner[1] is None:
            raise MigrationConflictError("The retired capture owner cannot be verified")
        # Use the same root conflict rows without changing either
        # revision or bypassing the retired-reader guard.
        if fence and (
            connection.execute(
                """UPDATE data_version SET optimistic_revision = optimistic_revision
                   WHERE data_version_id = ? AND project_id = ?
                     AND optimistic_revision = ? RETURNING data_version_id""",
                [version.data_version_id, project_id, owner[0]],
            ).fetchone() is None or connection.execute(
                """UPDATE migration_project SET optimistic_revision = optimistic_revision
                   WHERE project_id = ? RETURNING project_id""", [project_id],
            ).fetchone() is None
        ):
            raise MigrationConflictError("Retired capture references changed; reload")
        counts, blockers = read_retirement_references(connection, version)
        if blockers:
            raise MigrationConflictError(
                "Retired evidence is not isolated for this review. "
                + " ".join(reason.explanation for reason in blockers)
            )
        return SavedOdooRetiredCleanupContext(
            project_id, saved_data_id, version_number, version.workspace_id,
            version.data_version_id, version.content_hash, receipt.content_hash,
            definition.revision, int(owner[0]), str(owner[1]),
            version.manifest_hashes, version.row_counts, counts,
        )

    def record_retired_cleanup_plan(
        self, preview: SavedOdooCleanupPreview, *, operation_id: str, actor: ActorIdentity,
    ) -> SavedOdooCleanupPlan:
        """Commit an exact reviewed metadata inventory, never removal authority."""
        require_uuid(operation_id, "operation_id")
        expected = preview.context
        with self._connect(write=True) as connection:
            current = self._retired_cleanup_context(
                connection, expected.project_id, expected.saved_data_id,
                expected.version_number, fence=True,
            )
            if current != expected:
                raise MigrationConflictError("Retired cleanup review changed; prepare a new review")
            replay = cleanup_plan_for_operation(connection, operation_id)
            if replay is not None:
                if (
                    replay.preview != preview
                    or (replay.actor.issuer, replay.actor.subject_id)
                    != (actor.issuer, actor.subject_id)
                ):
                    raise MigrationOperationReplayError(
                        "Cleanup review operation belongs to different evidence or actor"
                    )
                return replay
            plan = SavedOdooCleanupPlan(operation_id, preview, actor, utc_now())
            insert_cleanup_plan(connection, plan)
            return plan

    def get_retired_cleanup_plan(
        self, project_id: str, saved_data_id: str, version_number: int, operation_id: str,
    ) -> SavedOdooCleanupPlan:
        """Reopen a historic receipt without asserting current cleanup readiness."""
        self._identifiers(project_id, saved_data_id)
        require_revision(version_number, "version_number")
        require_uuid(operation_id, "operation_id")
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            plan = cleanup_plan_for_operation(connection, operation_id)
            if plan is None or (
                plan.preview.context.project_id, plan.preview.context.saved_data_id,
                plan.preview.context.version_number,
            ) != (project_id, saved_data_id, version_number):
                raise MigrationNotFoundError("Saved cleanup review was not found")
            return plan

    def retention_impact_references(
        self, version: SavedOdooDataVersion
    ) -> SavedOdooRetentionReferences:
        """Read exact direct references and a bounded run page in one snapshot."""

        with self._connect() as connection:
            connection.begin()
            try:
                definition = self._get_definition(
                    connection, version.project_id, version.saved_data_id
                )
                current = self._get_version(
                    connection, version.project_id, version.saved_data_id,
                    version.version_number,
                )
                if current != version:
                    raise MigrationConflictError("Saved version changed; reload")
                self._workspace(
                    connection, version.project_id, version.workspace_id,
                    data_version_id=version.data_version_id, frozen=True,
                )
                counts, blockers = read_retirement_references(connection, version)
                if definition.latest_version is None or version.version_number >= definition.latest_version:
                    blockers = (SavedOdooRetirementBlocker.LATEST, *blockers)
                else:
                    try:
                        self._get_version(
                            connection, version.project_id, version.saved_data_id,
                            definition.latest_version,
                        )
                    except MigrationFoundationError:
                        blockers = (SavedOdooRetirementBlocker.LATEST_UNAVAILABLE, *blockers)
                close_revision, close_blocker = (None, None)
                if blockers == (SavedOdooRetirementBlocker.OPEN_CAPTURE,):
                    close_revision, close_blocker = self._internal_capture_close_revision(
                        connection, version,
                    )
                rows = connection.execute(
                    """SELECT r.run_number, r.state,
                              EXISTS(SELECT 1 FROM migration_workspace w
                                     WHERE w.workspace_id = ? AND w.migration_run_id = r.migration_run_id)
                       FROM migration_run r
                       WHERE r.project_id = ? AND r.data_version_id = ?
                       ORDER BY r.run_number LIMIT ?""",
                    [version.workspace_id, version.project_id, version.data_version_id,
                     MAX_RETENTION_RUN_DETAILS],
                ).fetchall()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return SavedOdooRetentionReferences(
            latest=definition.latest_version == version.version_number,
            saved_version_count=int(counts[0]),
            data_version_saved_references=int(counts[1]),
            capture_operation_count=int(counts[2]),
            restore_binding_count=int(counts[3]),
            child_data_version_count=int(counts[4]),
            credential_profile_count=int(counts[5]),
            run_count=int(counts[6]),
            workspace_count=int(counts[7]),
            runs=tuple(
                SavedOdooRunReference(int(row[0]), MigrationRunState(str(row[1])), bool(row[2]))
                for row in rows
            ),
            definition_revision=definition.revision,
            retirement_blockers=blockers,
            internal_capture_workspace_revision=close_revision,
            internal_capture_close_blocker=close_blocker,
            protected_use_count=counts[8],
        )

    def _internal_capture_close_revision(
        self, connection: duckdb.DuckDBPyConnection, version: SavedOdooDataVersion,
    ) -> tuple[int | None, str | None]:
        """Qualify an unused refresh successor, never a configured source."""
        operation = self._capture_operation(connection, version.operation_id)
        if operation is None or (
            operation.project_id, operation.saved_data_id, operation.configuration_revision,
            operation.workspace_id, operation.data_version_id,
        ) != (
            version.project_id, version.saved_data_id, version.configuration_revision,
            version.workspace_id, version.data_version_id,
        ):
            return None, "The internal capture operation cannot be verified."
        configuration_row = connection.execute(
            """SELECT definition_json, content_hash FROM saved_odoo_data_configuration
               WHERE saved_data_id = ? AND configuration_revision = ?""",
            [version.saved_data_id, version.configuration_revision],
        ).fetchone()
        if configuration_row is None:
            return None, "The internal capture configuration cannot be verified."
        configuration = self._decode_definition(str(configuration_row[0]), str(configuration_row[1]))
        if (
            configuration.project_id != version.project_id
            or configuration.saved_data_id != version.saved_data_id
            or configuration.configuration_revision != version.configuration_revision
            or configuration.source_workspace_id == version.workspace_id
        ):
            return None, "Do not close an ordinary or configured source workspace here."
        row = connection.execute(
            """SELECT w.optimistic_revision,
                      EXISTS(SELECT 1 FROM project_operation_intent i
                             WHERE i.project_id = w.project_id AND i.state = 'PENDING')
               FROM migration_workspace w
               JOIN data_version d ON d.data_version_id = w.data_version_id
               JOIN migration_run r ON r.migration_run_id = w.migration_run_id
               JOIN migration_workspace source ON source.workspace_id = ?
                 AND source.project_id = w.project_id
                 AND source.data_version_id = d.parent_data_version_id
               WHERE w.workspace_id = ? AND w.project_id = ? AND d.project_id = w.project_id
                 AND r.project_id = w.project_id AND r.data_version_id = d.data_version_id
                 AND w.data_version_id = ? AND w.state = 'OPEN'
                 AND w.recipe_application_id IS NULL AND d.purpose = 'AUTHORING'
                 AND r.purpose = 'AUTHORING' AND r.state = 'DRAFT'
                 AND r.target_binding_id IS NULL AND r.cutover_selection_id IS NULL
                 AND NOT EXISTS(SELECT 1 FROM saved_odoo_data_configuration c
                     WHERE json_extract_string(c.definition_json, '$.source_workspace_id') = w.workspace_id)""",
            [configuration.source_workspace_id, version.workspace_id,
             version.project_id, version.data_version_id],
        ).fetchone()
        if row is None:
            return None, "This workspace is not an isolated, unused internal refresh capture."
        if row[1]:
            return None, "Finish or recover pending work in this project before closing the capture."
        return int(row[0]), None

    def close_internal_capture(
        self, project_id: str, saved_data_id: str, version_number: int, *,
        expected_revision: int, expected_version_hash: str,
        workspace: MigrationWorkspace, expected_workspace_revision: int,
        actor: Actor,
    ) -> None:
        """Close an exact unused internal capture in the ordinary lifecycle.

        This does not retire data or claim exclusive control of workers already
        admitted outside the registry transaction.
        """
        self._identifiers(project_id, saved_data_id)
        require_revision(version_number, "version_number")
        require_revision(expected_revision, "expected_revision")
        require_revision(expected_workspace_revision, "expected_workspace_revision")
        require_hash(expected_version_hash, "expected_version_hash")
        with self._connect(write=True) as connection:
            version = self._get_version(connection, project_id, saved_data_id, version_number)
            definition = self._get_definition(connection, project_id, saved_data_id)
            if definition.revision != expected_revision or version.content_hash != expected_version_hash:
                raise MigrationConflictError("Saved version changed; reload before closing the capture")
            if definition.latest_version is None or version_number >= definition.latest_version:
                raise MigrationConflictError("The latest saved version must remain available")
            self._get_version(connection, project_id, saved_data_id, definition.latest_version)
            if (
                (workspace.workspace_id, workspace.project_id, workspace.data_version_id)
                != (version.workspace_id, version.project_id, version.data_version_id)
                or workspace.state is not MigrationWorkspaceState.OPEN
                or workspace.optimistic_revision != expected_workspace_revision
            ):
                raise MigrationConflictError("Capture workspace changed; reload before closing")
            self._workspace(connection, project_id, version.workspace_id,
                            data_version_id=version.data_version_id, frozen=True, admit=True)
            _, blockers = read_retirement_references(connection, version)
            if blockers != (SavedOdooRetirementBlocker.OPEN_CAPTURE,):
                raise MigrationConflictError("The capture has other references or is no longer open")
            actual_revision, close_blocker = self._internal_capture_close_revision(connection, version)
            if actual_revision != expected_workspace_revision or close_blocker is not None:
                raise MigrationConflictError(close_blocker or "Capture workspace changed; reload before closing")
            # Lock the definition and project alongside the DataVersion and
            # workspace CAS so current reference admissions cannot race this
            # registry mutation.
            if connection.execute(
                """UPDATE saved_odoo_data_definition SET revision = revision
                   WHERE saved_data_id = ? AND project_id = ? AND revision = ?
                   RETURNING saved_data_id""",
                [saved_data_id, project_id, expected_revision],
            ).fetchone() is None:
                raise MigrationConflictError("Saved configuration changed; reload before closing")
            now = utc_now()
            self._lock_retention_project(connection, project_id, now)
            FoundationRecordCodecs.write_workspace_revision(
                connection, replace(workspace, state=MigrationWorkspaceState.CLOSED,
                                    closed_at=now, updated_at=now),
                expected_revision=expected_workspace_revision,
                event_type="MIGRATION_WORKSPACE_CLOSED", actor=actor,
            )

    @staticmethod
    def _lock_retention_project(
        connection: duckdb.DuckDBPyConnection, project_id: str, now: datetime,
    ) -> None:
        """Serialize retention reference changes with generic root admissions."""
        if connection.execute(
            """UPDATE migration_project
               SET optimistic_revision = optimistic_revision + 1,
                   updated_at = greatest(updated_at, ?)
               WHERE project_id = ? RETURNING project_id""",
            [now.isoformat(), project_id],
        ).fetchone() is None:
            raise MigrationConflictError("Project changed; reload before continuing")

    def retire_version(
        self, project_id: str, saved_data_id: str, version_number: int, *,
        expected_revision: int, expected_version_hash: str, operation_id: str,
        actor: ActorIdentity,
        expected_workspace_id: str | None = None,
        capture_job_active: bool = False,
    ) -> SavedOdooVersionRetirement:
        """Retire an isolated older version without releasing its evidence."""
        self._identifiers(project_id, saved_data_id)
        require_revision(version_number, "version_number")
        require_revision(expected_revision, "expected_revision")
        require_hash(expected_version_hash, "expected_version_hash")
        require_uuid(operation_id, "operation_id")
        if expected_workspace_id is not None:
            require_uuid(expected_workspace_id, "expected_workspace_id")
        with self._connect(write=True) as connection:
            definition = self._get_definition(connection, project_id, saved_data_id)
            replay = retirement_for_operation(
                connection, operation_id, expected_workspace_id=expected_workspace_id,
            )
            if replay is not None:
                if (
                    (replay.project_id, replay.saved_data_id, replay.version_number,
                     replay.expected_revision, replay.version_hash, replay.actor.issuer,
                     replay.actor.subject_id)
                    != (project_id, saved_data_id, version_number, expected_revision,
                        expected_version_hash, actor.issuer, actor.subject_id)
                ):
                    raise MigrationOperationReplayError(
                        "Retirement operation was reused for different saved data"
                    )
                return replay
            if definition.revision != expected_revision:
                raise MigrationConflictError("Saved configuration changed; reload before retiring")
            version = self._get_version(connection, project_id, saved_data_id, version_number)
            if version.content_hash != expected_version_hash or (
                expected_workspace_id is not None and version.workspace_id != expected_workspace_id
            ):
                raise MigrationConflictError("Saved version changed; reload before retiring")
            if capture_job_active:
                raise MigrationConflictError("Wait for the current capture workspace action before retiring a version")
            if definition.latest_version is None or version_number >= definition.latest_version:
                raise MigrationConflictError("The latest saved version must remain available")
            self._get_version(connection, project_id, saved_data_id, definition.latest_version)
            self._workspace(
                connection, project_id, version.workspace_id,
                data_version_id=version.data_version_id, frozen=True, admit=True,
            )
            require_retirement_references_clear(connection, version)
            now = utc_now()
            receipt = SavedOdooVersionRetirement(
                project_id, saved_data_id, version_number, version.data_version_id,
                version.content_hash, operation_id, expected_revision, actor, now,
            )
            insert_saved_version_retirement(connection, receipt)
            self._update_definition(
                connection,
                replace(definition, revision=definition.revision + 1,
                        updated_at=max(definition.updated_at, now)),
                expected_revision,
            )
            # Generic creation commands use this same Project revision row.
            # Concurrent admission cannot commit a new direct reference after
            # retirement's reference check, even through an unrelated run.
            self._lock_retention_project(connection, project_id, now)
        return receipt

    def append_version(
        self,
        version: SavedOdooDataVersion,
        *,
        expected_revision: int,
        source_binding_hash: str | None,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooDataVersion]:
        """Publish one complete version and advance its pointer in one transaction."""

        require_revision(expected_revision)
        if source_binding_hash is not None:
            require_hash(source_binding_hash, "source_binding_hash")
        with self._connect(write=True) as connection:
            current = self._get_definition(
                connection, version.project_id, version.saved_data_id
            )
            replay = connection.execute(
                f"SELECT {_VERSION_COLUMNS}, {_VERSION_RETIRED} FROM saved_odoo_data_version WHERE operation_id = ?",
                [version.operation_id],
            ).fetchone()
            if replay is not None:
                previous = self._version(replay[:-1])
                if previous != version:
                    raise MigrationOperationReplayError(
                        "Capture operation was reused for different data"
                    )
                if bool(replay[-1]):
                    raise SavedOdooVersionRetiredError()
                return current, previous
            if current.revision != expected_revision:
                raise MigrationConflictError(
                    "Saved configuration changed during capture"
                )
            if version.configuration_revision != current.configuration_revision:
                raise MigrationConflictError(
                    "Capture used an earlier configuration revision"
                )
            if version.version_number != (current.latest_version or 0) + 1:
                raise MigrationConflictError("Saved data version number is stale")
            if source_binding_hash is not None:
                reviewed = connection.execute(
                    """SELECT 1 FROM saved_odoo_source_binding s
                       JOIN odoo_workspace_database_binding b
                         ON b.content_hash = s.source_binding_hash
                       JOIN odoo_database_generation_current c
                         ON c.organization_id = b.organization_id
                        AND c.scope_hash = b.scope_hash
                        AND c.generation_hash = b.generation_hash
                       WHERE s.saved_data_id = ? AND s.configuration_revision = ?
                         AND s.source_binding_hash = ? AND b.project_id = ?
                         AND b.workspace_id = ? AND b.role = 'SOURCE'""",
                    [
                        version.saved_data_id,
                        version.configuration_revision,
                        source_binding_hash,
                        version.project_id,
                        current.source_workspace_id,
                    ],
                ).fetchone()
                if reviewed is None:
                    raise MigrationConflictError(
                        "The source database generation changed during capture. Review and rebind its source; the previous saved version remains available"
                    )
            self._workspace(
                connection,
                version.project_id,
                version.workspace_id,
                data_version_id=version.data_version_id,
                frozen=True, admit=True,
            )
            self._insert_version(connection, version)
            updated = replace(
                current,
                latest_version=version.version_number,
                revision=current.revision + 1,
                updated_at=max(current.updated_at, version.captured_at),
            )
            self._update_definition(connection, updated, expected_revision)
        return updated, version

    def retain_company_capture(
        self,
        definition: SavedOdooDataDefinition,
        version: SavedOdooCompanyDataVersion,
        acceptance: CompanySourceAcceptanceReceipt,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]:
        """Pin the initial accepted group and advance its saved pointer atomically."""

        configuration = SavedOdooCompanyConfiguration.from_definition(definition)
        version.require_definition(definition)
        if (
            definition.revision != 1
            or definition.latest_version is not None
            or version.version_number != 1
        ):
            raise MigrationFoundationError(
                "Saved company capture must start at revision 1"
            )
        self._require_company_acceptance_binding(version, acceptance)
        with self._connect(write=True) as connection:
            replay = self._company_operation(
                connection,
                definition.project_id,
                definition.saved_data_id,
                version.operation_id,
            )
            if replay is not None:
                current, previous = replay
                if (
                    previous != version
                    or SavedOdooCompanyConfiguration.from_definition(current)
                    != configuration
                    or current.label != definition.label
                    or current.source_target_hash != definition.source_target_hash
                    or current.odoo_major != definition.odoo_major
                ):
                    raise MigrationOperationReplayError(
                        "Saved company retention operation was reused for different evidence"
                    )
                return replay
            existing = connection.execute(
                "SELECT 1 FROM saved_odoo_data_identity WHERE saved_data_id = ?",
                [definition.saved_data_id],
            ).fetchone()
            if existing is not None:
                raise MigrationOperationReplayError(
                    "Saved configuration identity is already used"
                )
            self._fence_company_retention(connection, version, acceptance)
            self._insert_definition(connection, definition)
            self._insert_verified_source_binding(
                connection, definition, acceptance.source_binding_hash
            )
            self._insert_version(connection, version)
            updated = replace(
                definition,
                latest_version=version.version_number,
                revision=definition.revision + 1,
                updated_at=max(definition.updated_at, version.captured_at),
            )
            self._update_definition(connection, updated, definition.revision)
        return updated, version

    def append_company_capture(
        self,
        configuration: SavedOdooCompanyConfiguration,
        version: SavedOdooCompanyDataVersion,
        acceptance: CompanySourceAcceptanceReceipt,
        *,
        expected_revision: int,
        expected_latest_version_hash: str,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]:
        """Append a new accepted group under an unchanged configuration and generation."""

        require_revision(expected_revision, "expected_revision")
        require_hash(expected_latest_version_hash, "expected_latest_version_hash")
        self._require_company_acceptance_binding(version, acceptance)
        if (
            version.version_number < 2
            or version.version_number != expected_revision
            or version.previous_version_hash != expected_latest_version_hash
        ):
            raise MigrationConflictError("Group refresh requires its exact latest predecessor")
        with self._connect(write=True) as connection:
            replay = self._company_operation(
                connection, version.project_id, version.saved_data_id, version.operation_id
            )
            if replay is not None:
                if (
                    replay[1] != version
                    or SavedOdooCompanyConfiguration.from_definition(replay[0]) != configuration
                ):
                    raise MigrationOperationReplayError(
                        "Saved company refresh operation was reused for different evidence"
                    )
                return replay
            current, latest = self._latest_company_pair(
                connection, version.project_id, version.saved_data_id
            )
            version.require_definition(current)
            if (
                current.revision != expected_revision
                or latest.content_hash != expected_latest_version_hash
                or version.version_number != latest.version_number + 1
                or SavedOdooCompanyConfiguration.from_definition(current) != configuration
            ):
                raise MigrationConflictError(
                    "Saved company configuration or latest version changed; review the refresh again"
                )
            if version.captured_at <= latest.captured_at or connection.execute(
                """SELECT 1 FROM saved_odoo_data_version
                   WHERE saved_data_id = ? AND (data_version_id = ? OR workspace_id = ?)""",
                [version.saved_data_id, version.data_version_id, version.workspace_id],
            ).fetchone() is not None:
                raise MigrationConflictError(
                    "Refresh requires a newly accepted company capture"
                )
            # The configured original source and fresh capture must refer to the
            # same declared generation, not merely an equal endpoint or record ID.
            self._require_company_configuration_generation(connection, current, acceptance)
            self._fence_company_retention(connection, version, acceptance)
            self._insert_version(connection, version)
            updated = replace(
                current,
                latest_version=version.version_number,
                revision=current.revision + 1,
                updated_at=max(current.updated_at, version.captured_at),
            )
            self._update_definition(connection, updated, expected_revision)
        return updated, version

    @staticmethod
    def _require_company_configuration_generation(
        connection: duckdb.DuckDBPyConnection,
        definition: SavedOdooDataDefinition,
        acceptance: CompanySourceAcceptanceReceipt,
    ) -> None:
        configured = connection.execute(
            """SELECT 1 FROM saved_odoo_source_binding s
               JOIN odoo_workspace_database_binding b ON b.content_hash = s.source_binding_hash
               WHERE s.saved_data_id = ? AND s.configuration_revision = ?
                 AND b.project_id = ? AND b.workspace_id = ? AND b.role = 'SOURCE'
                 AND b.organization_id = ? AND b.scope_hash = ? AND b.generation_hash = ?""",
            [definition.saved_data_id, definition.configuration_revision,
             definition.project_id, definition.source_workspace_id,
             acceptance.organization_id, acceptance.database_scope_hash, acceptance.generation_hash],
        ).fetchone()
        if configured is None:
            raise MigrationConflictError(
                "Saved company source generation changed; review a fresh configuration"
            )

    @staticmethod
    def _require_company_acceptance_binding(
        version: SavedOdooCompanyDataVersion, acceptance: CompanySourceAcceptanceReceipt,
    ) -> None:
        if (
            version.data_version_id != acceptance.data_version_id
            or version.project_id != acceptance.project_id
            or version.workspace_id != acceptance.source_workspace_id
            or version.acceptance_request_hash != acceptance.request_hash
            or version.source_package_hash != acceptance.package_hash
            or version.source_scope_hash != acceptance.scope_hash
            or version.data_version_revision != acceptance.expected_data_version_revision + 1
        ):
            raise MigrationFoundationError(
                "Saved company evidence does not match its source acceptance"
            )

    def _fence_company_retention(
        self,
        connection: duckdb.DuckDBPyConnection,
        version: SavedOdooCompanyDataVersion,
        acceptance: CompanySourceAcceptanceReceipt,
    ) -> None:
        self._require_company_acceptance(connection, version, acceptance)
        lock_saved_data_version_admission(connection, version.data_version_id)
        try:
            DuckDbOdooDatabaseBindingRepository.fence_current_binding(
                connection,
                workspace_id=version.workspace_id,
                project_id=version.project_id,
                role=OdooDatabaseBindingRole.SOURCE,
                scope_hash=acceptance.database_scope_hash,
                organization_id=acceptance.organization_id,
                expected_binding_hash=acceptance.source_binding_hash,
                expected_generation_hash=acceptance.generation_hash,
            )
        except OdooDatabaseGenerationConflict as error:
            raise MigrationConflictError(str(error)) from error

    @staticmethod
    def _require_company_acceptance(
        connection: duckdb.DuckDBPyConnection,
        version: SavedOdooCompanyDataVersion,
        acceptance: CompanySourceAcceptanceReceipt,
    ) -> None:
        # The application has already verified both freeze receipts, package
        # and every protected artifact. Fence the same immutable registry facts
        # in this transaction; no second artifact scan or separate DB owner.
        row = connection.execute(
            """SELECT d.frozen_at, i.detail_json, i.result_json
               FROM data_version d
               JOIN migration_workspace w ON w.data_version_id = d.data_version_id
               JOIN project_operation_intent i
                 ON i.owner_id = d.data_version_id AND i.project_id = d.project_id
               WHERE d.data_version_id = ? AND d.project_id = ?
                 AND d.state = 'FROZEN' AND d.optimistic_revision = ?
                 AND d.source_package_hash = ?
                 AND w.workspace_id = ? AND w.project_id = d.project_id
                 AND i.operation_id = ? AND i.owner_kind = 'DATA_VERSION'
                 AND i.kind = 'DATA_VERSION_FREEZE' AND i.request_hash = ?
                 AND i.expected_revision = ? AND i.state = 'COMMITTED'
                 AND i.stage = 'SOURCE_PACKAGE_FROZEN' AND i.last_error = ''""",
            [
                version.data_version_id,
                version.project_id,
                version.data_version_revision,
                version.source_package_hash,
                version.workspace_id,
                acceptance.operation_id,
                acceptance.request_hash,
                acceptance.expected_data_version_revision,
            ],
        ).fetchone()
        expected_detail = {
            "data_version_id": version.data_version_id,
            "frozen_at": version.captured_at.isoformat(),
            "package_hash": acceptance.package_hash,
            "package_revision": acceptance.package_revision,
            "company_acceptance": acceptance.to_dict(),
        }
        if (
            row is None
            or row[0] is None
            or datetime.fromisoformat(str(row[0])) != version.captured_at
            or json.loads(str(row[1])) != expected_detail
            or json.loads(str(row[2])) != {"data_version_id": version.data_version_id}
        ):
            raise MigrationConflictError(
                "Accepted company capture changed before retention"
            )

    def get_company_version_for_operation(
        self, project_id: str, saved_data_id: str, operation_id: str
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion] | None:
        """Resolve a completed group retention operation before scanning artifacts."""

        self._identifiers(project_id, saved_data_id)
        require_uuid(operation_id, "operation_id")
        with self._connect() as connection:
            return self._company_operation(
                connection, project_id, saved_data_id, operation_id
            )

    def _company_operation(
        self,
        connection: duckdb.DuckDBPyConnection,
        project_id: str,
        saved_data_id: str,
        operation_id: str,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion] | None:
        row = connection.execute(
            f"SELECT {_VERSION_COLUMNS}, {_VERSION_RETIRED} FROM saved_odoo_data_version WHERE operation_id = ?",
            [operation_id],
        ).fetchone()
        if row is None:
            if connection.execute(
                "SELECT 1 FROM saved_odoo_capture_operation WHERE operation_id = ?",
                [operation_id],
            ).fetchone() is not None:
                raise MigrationOperationReplayError(
                    "Capture operation belongs to an ordinary saved configuration"
                )
            return None
        if (row[2], row[3]) != (project_id, saved_data_id):
            raise MigrationOperationReplayError(
                "Capture operation belongs to another saved configuration"
            )
        return self._company_pair(connection, project_id, saved_data_id, row)

    def get_latest_company_version(
        self, project_id: str, saved_data_id: str,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]:
        """Admit the current retained group pointer and capture under one owner."""
        self._identifiers(project_id, saved_data_id)
        with self._connect() as connection:
            return self._latest_company_pair(connection, project_id, saved_data_id)

    def _latest_company_pair(
        self, connection: duckdb.DuckDBPyConnection, project_id: str, saved_data_id: str,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]:
        definition = self._get_retained_definition(connection, project_id, saved_data_id)
        SavedOdooCompanyConfiguration.from_definition(definition)
        row = connection.execute(
            f"SELECT {_VERSION_COLUMNS}, {_VERSION_RETIRED} FROM saved_odoo_data_version WHERE project_id = ? AND saved_data_id = ? AND version_number = ?",
            [project_id, saved_data_id, definition.latest_version],
        ).fetchone()
        if row is None:
            raise self._corruption()
        pair = self._company_pair(connection, project_id, saved_data_id, row, definition=definition)
        if pair[1].version_number != definition.latest_version:
            raise self._corruption()
        return pair

    def get_company_version(
        self,
        project_id: str,
        saved_data_id: str,
        version_number: int,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]:
        """Read the explicit group variant without falling through singleton readers."""

        self._identifiers(project_id, saved_data_id)
        require_revision(version_number, "version_number")
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT {_VERSION_COLUMNS}, {_VERSION_RETIRED} FROM saved_odoo_data_version WHERE project_id = ? AND saved_data_id = ? AND version_number = ?",
                [project_id, saved_data_id, version_number],
            ).fetchone()
            if row is None:
                raise MigrationNotFoundError("Saved Odoo data version was not found")
            result = self._company_pair(connection, project_id, saved_data_id, row)
            if result[1].version_number != version_number:
                raise self._corruption()
            return result

    def _company_pair(
        self,
        connection: duckdb.DuckDBPyConnection,
        project_id: str,
        saved_data_id: str,
        row: tuple[object, ...],
        *,
        definition: SavedOdooDataDefinition | None = None,
    ) -> tuple[SavedOdooDataDefinition, SavedOdooCompanyDataVersion]:
        definition = definition or self._get_retained_definition(
            connection, project_id, saved_data_id
        )
        version = self._retained_version(row[:-1])
        if not isinstance(version, SavedOdooCompanyDataVersion):
            raise MigrationFoundationError(
                "A retained multi-company saved set is required"
            )
        if bool(row[-1]):
            raise SavedOdooVersionRetiredError()
        version.require_definition(definition)
        if definition.latest_version is None or version.version_number > definition.latest_version:
            raise self._corruption()
        if version.previous_version_hash is not None:
            predecessor = connection.execute(
                """SELECT content_hash FROM saved_odoo_data_version
                   WHERE project_id = ? AND saved_data_id = ? AND version_number = ?""",
                [project_id, saved_data_id, version.version_number - 1],
            ).fetchone()
            if predecessor != (version.previous_version_hash,):
                raise self._corruption()
        return definition, version

    def get_version_for_operation(
        self, project_id: str, saved_data_id: str, operation_id: str
    ) -> SavedOdooDataVersion | None:
        """Resolve a completed capture retry without recapturing source records."""

        self._identifiers(project_id, saved_data_id)
        require_uuid(operation_id, "operation_id")
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            row = connection.execute(
                f"SELECT {_VERSION_COLUMNS}, {_VERSION_RETIRED} FROM saved_odoo_data_version WHERE operation_id = ?",
                [operation_id],
            ).fetchone()
        if row is None:
            return None
        version = self._version(row[:-1])
        if version.project_id != project_id or version.saved_data_id != saved_data_id:
            raise MigrationOperationReplayError(
                "Capture operation belongs to another saved configuration"
            )
        if bool(row[-1]):
            raise SavedOdooVersionRetiredError()
        return version

    def retained_data_version(self, data_version_id: str) -> bool:
        """Tell authorized cleanup whether immutable saved references retain data."""

        require_uuid(data_version_id, "data_version_id")
        with self._connect() as connection:
            row = connection.execute(
                """SELECT EXISTS(SELECT 1 FROM saved_odoo_data_version WHERE data_version_id = ?)
                   OR EXISTS(SELECT 1 FROM saved_odoo_capture_operation WHERE data_version_id = ?)""",
                [data_version_id, data_version_id],
            ).fetchone()
        return bool(row and row[0])

    def bind_capture_operation(
        self, operation: SavedOdooCaptureOperation
    ) -> SavedOdooCaptureOperation:
        """Retain one exact refresh workspace before remote publication begins."""

        with self._connect(write=True) as connection:
            current = self._get_definition(
                connection, operation.project_id, operation.saved_data_id
            )
            existing = self._capture_operation(connection, operation.operation_id)
            if existing is not None:
                if existing != operation:
                    raise MigrationOperationReplayError(
                        "Capture operation already belongs to another request"
                    )
                return existing
            if (
                current.revision != operation.expected_revision
                or current.configuration_revision != operation.configuration_revision
            ):
                raise MigrationConflictError(
                    "Saved configuration changed before capture started"
                )
            self._workspace(
                connection,
                operation.project_id,
                operation.workspace_id,
                data_version_id=operation.data_version_id, admit=True,
            )
            connection.execute(
                "INSERT INTO saved_odoo_capture_operation VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    operation.operation_id,
                    operation.project_id,
                    operation.saved_data_id,
                    operation.expected_revision,
                    operation.configuration_revision,
                    operation.workspace_id,
                    operation.data_version_id,
                    canonical_json(asdict(operation)),
                    operation.content_hash,
                ],
            )
        return operation

    def get_capture_operation(
        self, project_id: str, saved_data_id: str, operation_id: str
    ) -> SavedOdooCaptureOperation | None:
        """Recover a pending capture without provisioning a second workspace."""

        self._identifiers(project_id, saved_data_id)
        require_uuid(operation_id, "operation_id")
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            operation = self._capture_operation(connection, operation_id)
        if operation is not None and (
            operation.project_id != project_id
            or operation.saved_data_id != saved_data_id
        ):
            raise MigrationOperationReplayError(
                "Capture operation belongs to another saved configuration"
            )
        return operation

    def _capture_operation(
        self, connection: duckdb.DuckDBPyConnection, operation_id: str
    ) -> SavedOdooCaptureOperation | None:
        row = connection.execute(
            """SELECT operation_json, content_hash, operation_id, project_id,
               saved_data_id, expected_revision, configuration_revision, workspace_id,
               data_version_id FROM saved_odoo_capture_operation WHERE operation_id = ?""",
            [operation_id],
        ).fetchone()
        if row is None:
            return None
        payload = self._payload(
            str(row[0]), {item.name for item in fields(SavedOdooCaptureOperation)}
        )
        try:
            operation = SavedOdooCaptureOperation(
                operation_id=str(payload["operation_id"]),
                project_id=str(payload["project_id"]),
                saved_data_id=str(payload["saved_data_id"]),
                expected_revision=int(str(payload["expected_revision"])),
                configuration_revision=int(str(payload["configuration_revision"])),
                workspace_id=str(payload["workspace_id"]),
                data_version_id=str(payload["data_version_id"]),
                created_at=datetime.fromisoformat(str(payload["created_at"])),
            )
        except (KeyError, ValueError, TypeError) as error:
            raise self._corruption() from error
        if operation.content_hash != str(row[1]) or tuple(row[2:]) != (
            operation.operation_id,
            operation.project_id,
            operation.saved_data_id,
            operation.expected_revision,
            operation.configuration_revision,
            operation.workspace_id,
            operation.data_version_id,
        ):
            raise self._corruption()
        self._workspace(
            connection,
            operation.project_id,
            operation.workspace_id,
            data_version_id=operation.data_version_id,
        )
        return operation

    def bind_restore(self, binding: SavedOdooRestoreBinding) -> SavedOdooRestoreBinding:
        """Bind a fresh workspace to exactly one retained source generation."""

        with self._connect(write=True) as connection:
            existing = self._binding(connection, binding.workspace_id)
            if existing is not None:
                if existing != binding:
                    raise MigrationOperationReplayError(
                        "Restore workspace is already bound"
                    )
                return existing
            version = self._get_version(
                connection,
                binding.project_id,
                binding.saved_data_id,
                binding.version_number,
            )
            if (
                version.workspace_id != binding.source_workspace_id
                or version.data_version_id != binding.data_version_id
            ):
                raise MigrationFoundationError(
                    "Restore source does not match the saved version"
                )
            self._workspace(
                connection,
                binding.project_id,
                binding.workspace_id,
                data_version_id=binding.data_version_id,
                frozen=True, admit=True,
            )
            connection.execute(
                "INSERT INTO saved_odoo_restore_binding VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    binding.workspace_id,
                    binding.project_id,
                    binding.saved_data_id,
                    binding.version_number,
                    binding.source_workspace_id,
                    binding.data_version_id,
                    binding.generation_id,
                    canonical_json(asdict(binding)),
                    binding.content_hash,
                ],
            )
        return binding

    def get_restore_binding(self, workspace_id: str) -> SavedOdooRestoreBinding | None:
        """Read a restore binding after the caller has authorized the workspace."""

        require_uuid(workspace_id, "workspace_id")
        with self._connect() as connection:
            return self._binding(connection, workspace_id)

    def get_restore_binding_for_generation(
        self, project_id: str, saved_data_id: str, generation_id: str
    ) -> SavedOdooRestoreBinding | None:
        """Find the exact previously created restore operation without provisioning."""

        self._identifiers(project_id, saved_data_id)
        require_uuid(generation_id, "generation_id")
        with self._connect() as connection:
            row = connection.execute(
                """SELECT workspace_id FROM saved_odoo_restore_binding
                   WHERE project_id = ? AND saved_data_id = ? AND generation_id = ?""",
                [project_id, saved_data_id, generation_id],
            ).fetchone()
            if row is None:
                return None
            binding = self._binding(connection, str(row[0]))
            if binding is None or (
                binding.project_id != project_id or binding.saved_data_id != saved_data_id
                or binding.generation_id != generation_id
            ):
                raise self._corruption()
            return binding

    def list_restore_bindings(
        self, project_id: str, saved_data_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[SavedOdooRestoreBinding, ...]:
        """Page all restore generations for a saved definition in one bulk read."""

        self._identifiers(project_id, saved_data_id)
        self._page(limit, offset)
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            rows = connection.execute(
                """SELECT binding_json, content_hash, workspace_id FROM saved_odoo_restore_binding
                   WHERE project_id = ? AND saved_data_id = ?
                   ORDER BY json_extract_string(binding_json, '$.created_at'), workspace_id
                   LIMIT ? OFFSET ?""",
                [project_id, saved_data_id, limit, offset],
            ).fetchall()
        bindings = tuple(
            self._decode_binding(str(row[0]), str(row[1]), str(row[2])) for row in rows
        )
        if any(
            item.project_id != project_id or item.saved_data_id != saved_data_id
            for item in bindings
        ):
            raise self._corruption()
        return bindings

    def list_project_restore_bindings(
        self, project_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[SavedOdooRestoreBinding, ...]:
        """Page journals across saved configurations in an authorized Project."""

        require_uuid(project_id, "project_id")
        self._page(limit, offset)
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT binding_json, content_hash, workspace_id FROM saved_odoo_restore_binding
                   WHERE project_id = ? ORDER BY workspace_id LIMIT ? OFFSET ?""",
                [project_id, limit, offset],
            ).fetchall()
        bindings = tuple(
            self._decode_binding(str(row[0]), str(row[1]), str(row[2])) for row in rows
        )
        if any(item.project_id != project_id for item in bindings):
            raise self._corruption()
        return bindings

    def existing_restore_profile_ids(
        self, project_id: str, saved_data_id: str, profile_ids: tuple[str, ...]
    ) -> frozenset[str]:
        """Locate only the bounded imported identity set, regardless of pagination."""
        self._identifiers(project_id, saved_data_id)
        if (
            not profile_ids
            or len(profile_ids) > 100
            or len(set(profile_ids)) != len(profile_ids)
        ):
            raise MigrationFoundationError(
                "Imported destination profile identities are invalid"
            )
        for identifier in profile_ids:
            require_uuid(identifier, "profile_id")
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            return self._existing_profile_ids(
                connection, project_id, saved_data_id, profile_ids
            )

    @staticmethod
    def _existing_profile_ids(connection, project_id, saved_data_id, profile_ids):
        rows = connection.execute(
            """SELECT profile_id, project_id, saved_data_id
               FROM saved_odoo_restore_profile WHERE profile_id = ANY(?)""",
            [list(profile_ids)],
        ).fetchall()
        if any(
            (project, saved) != (project_id, saved_data_id)
            for _, project, saved in rows
        ):
            raise MigrationOperationReplayError(
                "Imported destination profile identity is already used"
            )
        return frozenset(str(identifier) for identifier, _, _ in rows)

    def save_imported_restore_profiles(
        self,
        definition: SavedOdooDataDefinition,
        profiles: tuple[SavedOdooRestoreProfile, ...],
    ) -> None:
        """Publish missing portable profiles together; never replace later edits."""
        identifiers = tuple(profile.profile_id for profile in profiles)
        if (
            definition.latest_version is None
            or not profiles
            or len(profiles) > 100
            or len(set(identifiers)) != len(identifiers)
            or any(
                profile.project_id != definition.project_id
                or profile.saved_data_id != definition.saved_data_id
                or profile.revision != 1
                or profile.credential_workspace_id is not None
                for profile in profiles
            )
        ):
            raise MigrationFoundationError("Imported destination profiles are invalid")
        with self._connect(write=True) as connection:
            current = self._get_definition(
                connection, definition.project_id, definition.saved_data_id
            )
            if current != definition:
                raise MigrationConflictError(
                    "The imported source changed; retry admission"
                )
            existing = self._existing_profile_ids(
                connection, definition.project_id, definition.saved_data_id, identifiers
            )
            values = [
                self._profile_values(profile)
                for profile in profiles
                if profile.profile_id not in existing
            ]
            if values:
                connection.executemany(
                    "INSERT INTO saved_odoo_restore_profile VALUES (?, ?, ?, ?, ?, ?, ?)",
                    values,
                )

    def save_restore_profile(
        self, profile: SavedOdooRestoreProfile, *, expected_revision: int | None
    ) -> SavedOdooRestoreProfile:
        """Remember destination choices under optimistic revision control."""

        if expected_revision is not None:
            require_revision(expected_revision)
            if profile.revision != expected_revision:
                raise MigrationConflictError("Restore profile revision is stale")
        elif profile.revision != 1:
            raise MigrationFoundationError("A restore profile must start at revision 1")
        with self._connect(write=True) as connection:
            self._get_definition(connection, profile.project_id, profile.saved_data_id)
            if profile.credential_workspace_id is not None:
                self._workspace(
                    connection, profile.project_id, profile.credential_workspace_id, admit=True
                )
            row = connection.execute(
                """SELECT profile_json, content_hash, profile_id, project_id,
                   saved_data_id, revision, credential_workspace_id
                   FROM saved_odoo_restore_profile WHERE profile_id = ?""",
                [profile.profile_id],
            ).fetchone()
            if row is None:
                if expected_revision is not None:
                    raise MigrationNotFoundError("Restore profile was not found")
                connection.execute(
                    "INSERT INTO saved_odoo_restore_profile VALUES (?, ?, ?, ?, ?, ?, ?)",
                    self._profile_values(profile),
                )
                return profile
            current = self._profile(row)
            if expected_revision is None:
                if current != profile:
                    raise MigrationOperationReplayError(
                        "Restore profile identity is already used"
                    )
                return current
            if current.revision != expected_revision:
                raise MigrationConflictError(
                    "Restore profile changed in another request"
                )
            if (
                current.project_id != profile.project_id
                or current.saved_data_id != profile.saved_data_id
                or current.created_at != profile.created_at
            ):
                raise MigrationFoundationError(
                    "Restore profile ownership cannot change"
                )
            updated = replace(profile, revision=expected_revision + 1)
            updated_row = connection.execute(
                """UPDATE saved_odoo_restore_profile SET revision = ?, credential_workspace_id = ?,
                   profile_json = ?, content_hash = ? WHERE profile_id = ?
                   AND project_id = ? AND saved_data_id = ? AND revision = ? RETURNING profile_id""",
                [
                    updated.revision,
                    updated.credential_workspace_id,
                    canonical_json(asdict(updated)),
                    updated.content_hash,
                    updated.profile_id,
                    updated.project_id,
                    updated.saved_data_id,
                    expected_revision,
                ],
            ).fetchone()
            if updated_row is None:
                raise MigrationConflictError("Restore profile revision is stale")
        return updated

    def get_restore_profile(
        self, project_id: str, saved_data_id: str, profile_id: str
    ) -> SavedOdooRestoreProfile:
        """Read one remembered destination inside its exact capture definition."""

        self._identifiers(project_id, saved_data_id)
        require_uuid(profile_id, "profile_id")
        with self._connect() as connection:
            row = connection.execute(
                """SELECT profile_json, content_hash, profile_id, project_id,
                   saved_data_id, revision, credential_workspace_id FROM saved_odoo_restore_profile
                   WHERE project_id = ? AND saved_data_id = ? AND profile_id = ?""",
                [project_id, saved_data_id, profile_id],
            ).fetchone()
        if row is None:
            raise MigrationNotFoundError(
                "Restore profile was not found in this saved configuration"
            )
        return self._profile(row)

    def list_restore_profiles(
        self, project_id: str, saved_data_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[SavedOdooRestoreProfile, ...]:
        """List bounded destination settings without contacting Odoo or secrets."""

        self._identifiers(project_id, saved_data_id)
        self._page(limit, offset)
        with self._connect() as connection:
            self._get_definition(connection, project_id, saved_data_id)
            rows = connection.execute(
                """SELECT profile_json, content_hash, profile_id, project_id,
                   saved_data_id, revision, credential_workspace_id FROM saved_odoo_restore_profile
                   WHERE project_id = ? AND saved_data_id = ? ORDER BY profile_id LIMIT ? OFFSET ?""",
                [project_id, saved_data_id, limit, offset],
            ).fetchall()
        return tuple(self._profile(row) for row in rows)

    @staticmethod
    def _profile_values(profile: SavedOdooRestoreProfile) -> list[object]:
        return [
            profile.profile_id,
            profile.project_id,
            profile.saved_data_id,
            profile.revision,
            profile.credential_workspace_id,
            canonical_json(asdict(profile)),
            profile.content_hash,
        ]

    def _profile(self, row: tuple[object, ...]) -> SavedOdooRestoreProfile:
        payload = self._payload(
            str(row[0]), {item.name for item in fields(SavedOdooRestoreProfile)}
        )
        try:
            profile = SavedOdooRestoreProfile(
                profile_id=str(payload["profile_id"]),
                project_id=str(payload["project_id"]),
                saved_data_id=str(payload["saved_data_id"]),
                label=str(payload["label"]),
                revision=int(str(payload["revision"])),
                connection_mode=str(payload["connection_mode"]),
                base_url=str(payload["base_url"]),
                database=str(payload["database"]),
                company_name=str(payload["company_name"]),
                credential_workspace_id=None
                if payload["credential_workspace_id"] is None
                else str(payload["credential_workspace_id"]),
                settings_json=str(payload["settings_json"]),
                created_at=datetime.fromisoformat(str(payload["created_at"])),
                updated_at=datetime.fromisoformat(str(payload["updated_at"])),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise self._corruption() from error
        if profile.content_hash != str(row[1]) or tuple(
            self._profile_values(profile)[:5]
        ) != tuple(row[2:]):
            raise self._corruption()
        return profile

    def _binding(
        self, connection: duckdb.DuckDBPyConnection, workspace_id: str
    ) -> SavedOdooRestoreBinding | None:
        row = connection.execute(
            "SELECT binding_json, content_hash FROM saved_odoo_restore_binding WHERE workspace_id = ?",
            [workspace_id],
        ).fetchone()
        if row is None:
            return None
        binding = self._decode_binding(str(row[0]), str(row[1]), workspace_id)
        source = self._get_version(
            connection,
            binding.project_id,
            binding.saved_data_id,
            binding.version_number,
        )
        if (
            source.workspace_id != binding.source_workspace_id
            or source.data_version_id != binding.data_version_id
        ):
            raise self._corruption()
        self._workspace(
            connection,
            binding.project_id,
            binding.workspace_id,
            data_version_id=binding.data_version_id,
            frozen=True,
        )
        return binding

    def _decode_binding(
        self, encoded: str, expected_hash: str, workspace_id: str
    ) -> SavedOdooRestoreBinding:
        payload = self._payload(
            encoded, {item.name for item in fields(SavedOdooRestoreBinding)}
        )
        try:
            binding = SavedOdooRestoreBinding(
                project_id=str(payload["project_id"]),
                workspace_id=str(payload["workspace_id"]),
                saved_data_id=str(payload["saved_data_id"]),
                version_number=int(str(payload["version_number"])),
                source_workspace_id=str(payload["source_workspace_id"]),
                data_version_id=str(payload["data_version_id"]),
                generation_id=str(payload["generation_id"]),
                created_at=datetime.fromisoformat(str(payload["created_at"])),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise self._corruption() from error
        if (
            binding.workspace_id != workspace_id
            or binding.content_hash != expected_hash
        ):
            raise self._corruption()
        return binding

    def _get_definition(
        self, connection: duckdb.DuckDBPyConnection, project_id: str, saved_data_id: str
    ) -> SavedOdooDataDefinition:
        definition = self._get_retained_definition(connection, project_id, saved_data_id)
        require_singleton_saved_definition(definition)
        return definition

    def _get_retained_definition(
        self, connection: duckdb.DuckDBPyConnection, project_id: str, saved_data_id: str
    ) -> SavedOdooDataDefinition:
        row = connection.execute(
            f"SELECT {_DEFINITION_COLUMNS} FROM saved_odoo_data_definition WHERE project_id = ? AND saved_data_id = ?",
            [project_id, saved_data_id],
        ).fetchone()
        if row is None:
            raise MigrationNotFoundError(
                "Saved Odoo configuration was not found in this project"
            )
        return self._definition(row)

    def _get_version(
        self,
        connection: duckdb.DuckDBPyConnection,
        project_id: str,
        saved_data_id: str,
        version_number: int,
    ) -> SavedOdooDataVersion:
        row = connection.execute(
            f"SELECT {_VERSION_COLUMNS}, {_VERSION_RETIRED} FROM saved_odoo_data_version WHERE project_id = ? AND saved_data_id = ? AND version_number = ?",
            [project_id, saved_data_id, version_number],
        ).fetchone()
        if row is None:
            raise MigrationNotFoundError("Saved Odoo data version was not found")
        version = self._version(row[:-1])
        if (version.project_id, version.saved_data_id, version.version_number) != (
            project_id,
            saved_data_id,
            version_number,
        ):
            raise self._corruption()
        if bool(row[-1]):
            raise SavedOdooVersionRetiredError()
        return version

    @staticmethod
    def _workspace(
        connection: duckdb.DuckDBPyConnection,
        project_id: str,
        workspace_id: str,
        *,
        data_version_id: str | None = None,
        frozen: bool = False,
        admit: bool = False,
    ) -> None:
        row = connection.execute(
            """SELECT w.project_id, w.data_version_id, d.state, d.project_id,
                      EXISTS (SELECT 1 FROM project_operation_intent i
                              WHERE i.project_id = d.project_id
                                AND i.owner_kind = 'DATA_VERSION'
                                AND i.owner_id = d.data_version_id
                                AND i.kind = 'DATA_VERSION_FREEZE'
                                AND i.state = 'COMMITTED'
                                AND json_extract_string(i.detail_json, '$.company_acceptance.operation_id') IS NOT NULL)
               FROM migration_workspace w JOIN data_version d ON d.data_version_id = w.data_version_id
               WHERE w.workspace_id = ?""",
            [workspace_id],
        ).fetchone()
        if row is None or str(row[0]) != project_id or str(row[3]) != project_id:
            raise MigrationNotFoundError(
                "Saved Odoo workspace was not found in this project"
            )
        if data_version_id is not None and str(row[1]) != data_version_id:
            raise MigrationFoundationError(
                "Saved Odoo workspace belongs to another data version"
            )
        if bool(row[4]):
            raise MigrationConflictError(MULTI_COMPANY_ACCEPTED_SOURCE_MESSAGE)
        if frozen and str(row[2]) != "FROZEN":
            raise MigrationFoundationError(
                "Only a complete accepted data version can be saved"
            )
        if admit:
            lock_saved_data_version_admission(connection, str(row[1]))

    @staticmethod
    def _definition_columns(definition: SavedOdooDataDefinition) -> tuple[object, ...]:
        return (
            definition.saved_data_id,
            definition.project_id,
            definition.revision,
            definition.configuration_revision,
            definition.latest_version,
        )

    @classmethod
    def _definition_values(cls, definition: SavedOdooDataDefinition) -> list[object]:
        return [
            *cls._definition_columns(definition),
            canonical_json(asdict(definition)),
            definition.content_hash,
        ]

    def _insert_definition(
        self,
        connection: duckdb.DuckDBPyConnection,
        definition: SavedOdooDataDefinition,
    ) -> None:
        connection.execute(
            "INSERT INTO saved_odoo_data_identity VALUES (?, ?)",
            [definition.saved_data_id, definition.project_id],
        )
        connection.execute(
            "INSERT INTO saved_odoo_data_definition VALUES (?, ?, ?, ?, ?, ?, ?)",
            self._definition_values(definition),
        )
        self._insert_configuration(connection, definition)

    @staticmethod
    def _insert_version(
        connection: duckdb.DuckDBPyConnection,
        version: SavedOdooDataVersion | SavedOdooCompanyDataVersion,
    ) -> None:
        connection.execute(
            "INSERT INTO saved_odoo_data_version VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                version.saved_data_id,
                version.project_id,
                version.version_number,
                version.configuration_revision,
                version.workspace_id,
                version.data_version_id,
                version.operation_id,
                canonical_json(asdict(version)),
                version.content_hash,
            ],
        )

    def _update_definition(
        self,
        connection: duckdb.DuckDBPyConnection,
        definition: SavedOdooDataDefinition,
        expected_revision: int,
    ) -> None:
        values = self._definition_values(definition)
        row = connection.execute(
            """UPDATE saved_odoo_data_definition SET revision = ?, configuration_revision = ?,
               latest_version = ?, definition_json = ?, content_hash = ?
               WHERE saved_data_id = ? AND project_id = ? AND revision = ? RETURNING saved_data_id""",
            [
                *values[2:],
                definition.saved_data_id,
                definition.project_id,
                expected_revision,
            ],
        ).fetchone()
        if row is None:
            raise MigrationConflictError("Saved Odoo data revision is stale")

    @staticmethod
    def _insert_configuration(
        connection: duckdb.DuckDBPyConnection, definition: SavedOdooDataDefinition
    ) -> None:
        connection.execute(
            "INSERT INTO saved_odoo_data_configuration VALUES (?, ?, ?, ?)",
            [
                definition.saved_data_id,
                definition.configuration_revision,
                canonical_json(asdict(definition)),
                definition.content_hash,
            ],
        )

    def _definition(self, row: tuple[object, ...]) -> SavedOdooDataDefinition:
        definition = self._decode_definition(str(row[5]), str(row[6]))
        if self._definition_columns(definition) != row[:5] or (
            definition.is_company_set
            and (
                definition.configuration_revision != 1
                or definition.latest_version is None
                or definition.revision != definition.latest_version + 1
            )
        ):
            raise self._corruption()
        return definition

    def _decode_definition(
        self, encoded: str, expected_hash: str
    ) -> SavedOdooDataDefinition:
        payload = self._payload(
            encoded, {item.name for item in fields(SavedOdooDataDefinition)}
        )
        try:
            definition = SavedOdooDataDefinition(
                saved_data_id=str(payload["saved_data_id"]),
                project_id=str(payload["project_id"]),
                label=str(payload["label"]),
                revision=int(str(payload["revision"])),
                source_workspace_id=str(payload["source_workspace_id"]),
                source_target_hash=str(payload["source_target_hash"]),
                source_company_hash=str(payload["source_company_hash"]),
                odoo_major=int(str(payload["odoo_major"])),
                config_json=str(payload["config_json"]),
                latest_version=None
                if payload["latest_version"] is None
                else int(str(payload["latest_version"])),
                created_at=datetime.fromisoformat(str(payload["created_at"])),
                updated_at=datetime.fromisoformat(str(payload["updated_at"])),
                configuration_revision=int(str(payload["configuration_revision"])),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise self._corruption() from error
        if definition.content_hash != expected_hash:
            raise self._corruption()
        if definition.is_company_set:
            try:
                SavedOdooCompanyConfiguration.from_definition(definition)
            except ValueError as error:
                raise self._corruption() from error
        return definition

    def _decode_version(self, encoded: str, expected_hash: str) -> SavedOdooDataVersion:
        payload = self._payload(
            encoded, {item.name for item in fields(SavedOdooDataVersion)}
        )
        try:
            version = SavedOdooDataVersion(
                saved_data_id=str(payload["saved_data_id"]),
                project_id=str(payload["project_id"]),
                version_number=int(str(payload["version_number"])),
                configuration_revision=int(str(payload["configuration_revision"])),
                workspace_id=str(payload["workspace_id"]),
                data_version_id=str(payload["data_version_id"]),
                source_selection_hash=str(payload["source_selection_hash"]),
                manifest_hashes=tuple(
                    (str(pair[0]), str(pair[1]))
                    for pair in self._pairs(payload["manifest_hashes"])
                ),
                row_counts=tuple(
                    (str(pair[0]), int(str(pair[1])))
                    for pair in self._pairs(payload["row_counts"])
                ),
                captured_at=datetime.fromisoformat(str(payload["captured_at"])),
                operation_id=str(payload["operation_id"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise self._corruption() from error
        if version.content_hash != expected_hash:
            raise self._corruption()
        return version

    def _decode_retained_version(
        self, encoded: str, expected_hash: str
    ) -> SavedOdooDataVersion | SavedOdooCompanyDataVersion:
        try:
            raw = json.loads(encoded)
        except (ValueError, RecursionError) as error:
            raise self._corruption() from error
        if (
            isinstance(raw, dict)
            and raw.get("capture_kind") == SAVED_ODOO_COMPANY_SET_KIND
        ):
            return self._decode_company_version(encoded, expected_hash)
        return self._decode_version(encoded, expected_hash)

    def _decode_company_version(
        self, encoded: str, expected_hash: str
    ) -> SavedOdooCompanyDataVersion:
        payload = self._payload(
            encoded, {item.name for item in fields(SavedOdooCompanyDataVersion)}
        )
        try:
            version = SavedOdooCompanyDataVersion(
                saved_data_id=str(payload["saved_data_id"]),
                project_id=str(payload["project_id"]),
                version_number=int(str(payload["version_number"])),
                configuration_revision=int(str(payload["configuration_revision"])),
                workspace_id=str(payload["workspace_id"]),
                data_version_id=str(payload["data_version_id"]),
                data_version_revision=int(str(payload["data_version_revision"])),
                acceptance_request_hash=str(payload["acceptance_request_hash"]),
                source_package_hash=str(payload["source_package_hash"]),
                source_scope_hash=str(payload["source_scope_hash"]),
                projection_hash=str(payload["projection_hash"]),
                manifest_hashes=tuple(
                    (str(pair[0]), str(pair[1]))
                    for pair in self._pairs(payload["manifest_hashes"])
                ),
                row_counts=tuple(
                    (str(pair[0]), int(str(pair[1])))
                    for pair in self._pairs(payload["row_counts"])
                ),
                captured_at=datetime.fromisoformat(str(payload["captured_at"])),
                operation_id=str(payload["operation_id"]),
                operation_request_hash=str(payload["operation_request_hash"]),
                previous_version_hash=(
                    None if payload["previous_version_hash"] is None
                    else str(payload["previous_version_hash"])
                ),
                capture_kind=str(payload["capture_kind"]),
                contract_version=int(str(payload["contract_version"])),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise self._corruption() from error
        if version.content_hash != expected_hash or canonical_json(
            asdict(version)
        ) != canonical_json(payload):
            raise self._corruption()
        return version

    def _version(self, row: tuple[object, ...]) -> SavedOdooDataVersion:
        version = self._retained_version(row)
        if isinstance(version, SavedOdooCompanyDataVersion):
            raise SavedOdooCompanySetWorkflowError()
        return version

    def _retained_version(
        self, row: tuple[object, ...]
    ) -> SavedOdooDataVersion | SavedOdooCompanyDataVersion:
        version = self._decode_retained_version(str(row[0]), str(row[1]))
        if tuple(row[2:]) != (
            version.project_id,
            version.saved_data_id,
            version.version_number,
            version.configuration_revision,
            version.workspace_id,
            version.data_version_id,
            version.operation_id,
        ):
            raise self._corruption()
        return version

    def _payload(self, encoded: str, expected_keys: set[str]) -> dict[str, object]:
        try:
            raw: object = json.loads(encoded)
        except (ValueError, RecursionError) as error:
            raise self._corruption() from error
        if not isinstance(raw, dict) or set(raw) != expected_keys:
            raise self._corruption()
        return {str(key): value for key, value in raw.items()}

    @staticmethod
    def _pairs(value: object) -> tuple[tuple[object, object], ...]:
        if not isinstance(value, list) or any(
            not isinstance(pair, list) or len(pair) != 2 for pair in value
        ):
            raise MigrationFoundationError("Saved Odoo model values are invalid")
        return tuple((pair[0], pair[1]) for pair in value)

    @staticmethod
    def _identifiers(project_id: str, saved_data_id: str) -> None:
        require_uuid(project_id, "project_id")
        require_uuid(saved_data_id, "saved_data_id")

    @staticmethod
    def _page(limit: int, offset: int) -> None:
        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 1 <= limit <= 500
            or not isinstance(offset, int)
            or isinstance(offset, bool)
            or offset < 0
        ):
            raise MigrationFoundationError("Saved Odoo data page is outside its bounds")

    def _corruption(self) -> MigrationStorageCompatibilityError:
        return MigrationStorageCompatibilityError(str(self.database.registry_path))
