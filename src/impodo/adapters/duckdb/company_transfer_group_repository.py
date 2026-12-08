"""Persist real Project-owned DRAFT group roots, immutable revisions and intents.

No child MigrationRun or workspace is provisioned. The registry contains only
local owner identities, hashes and authenticated protected-evidence references.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

import duckdb

from impodo.application.data_version.company_acceptance_receipt import (
    CompanyArchiveSourceAcceptanceReceipt,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupControlRequest,
    CompanyGroupDraftArtifactReference,
    CompanyGroupDraftOwner,
    CompanyGroupDraftRequest,
    CompanyGroupDraftRevision,
)
from impodo.application.data_version.company_mapping_selection_contracts import (
    CompanyMappingSelectionReceipt,
    company_mapping_group_id,
)
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
    OdooDatabaseGenerationConflict,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
    require_revision,
    require_uuid,
    utc_now,
)
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import Actor

from .company_group_child_root_proof import require_group_draft_intent
from .company_group_execution_guard import require_no_group_execution
from .migration_foundation_repository import MigrationFoundationRepository
from .odoo_database_binding_repository import DuckDbOdooDatabaseBindingRepository
from .project_evidence_fences import require_no_pending_project_deletion
from .registry_transaction import RegistryTransactionCoordinator
from .schema.migration_registry import ensure_migration_registry_schema

_OWNER_KIND = "COMPANY_TRANSFER_GROUP"
_STAGE = "GROUP_DRAFT_COMMITTED"


class DuckDbCompanyTransferGroupRepository:
    """Use one registry transaction for each reservation or visible draft revision."""

    def __init__(self, foundation: MigrationFoundationRepository) -> None:
        self.foundation = foundation
        self.database = foundation.database
        self._transactions = RegistryTransactionCoordinator(self.database)

    @contextmanager
    def _transaction(self) -> Iterator[duckdb.DuckDBPyConnection]:
        try:
            with self._transactions.transaction() as connection:
                ensure_migration_registry_schema(
                    connection, self.database.registry_path
                )
                yield connection
        except (duckdb.TransactionException, duckdb.ConstraintException) as error:
            raise MigrationConflictError(
                "Company group draft changed concurrently; reload before saving"
            ) from error

    def reserve(
        self,
        request: CompanyGroupDraftRequest,
        *,
        actor: Actor,
    ) -> CompanyGroupDraftRevision | None:
        """Reserve an exact pending DRAFT or return the original committed revision."""
        with self._transaction() as connection:
            existing = self._intent(connection, request.operation_id)
            if existing is not None:
                self._require_intent(existing, request, actor)
                if existing.state is MigrationOperationState.COMMITTED:
                    return self._committed_revision(connection, request.owner, existing)
            self._fence_owners(connection, request)
            require_no_group_execution(connection, request.owner.group_id)
            self._require_current_mapping_selection(connection, request)
            self._require_group_revision(connection, request)
            if existing is None:
                intent = self.foundation._reserve_intent(
                    operation_id=request.operation_id,
                    project_id=request.owner.project_id,
                    owner_kind=_OWNER_KIND,
                    owner_id=request.owner.group_id,
                    kind=MigrationOperationKind.COMPANY_GROUP_DRAFT_SAVE,
                    request_hash=request.request_hash,
                    expected_revision=request.expected_revision,
                    detail={"draft_request": request.to_dict()},
                    actor=actor,
                    connection=connection,
                )
                self._require_intent(intent, request, actor)
        return None

    def commit(
        self,
        request: CompanyGroupDraftRequest,
        manifest: CompanyGroupDraftArtifactReference,
        *,
        actor: Actor,
    ) -> CompanyGroupDraftRevision:
        """Publish the exact protected revision, root CAS and intent atomically."""
        with self._transaction() as connection:
            intent = self._intent(connection, request.operation_id)
            if intent is None:
                raise MigrationOperationReplayError(
                    "Company group draft operation was not reserved"
                )
            self._require_intent(intent, request, actor)
            if intent.state is MigrationOperationState.COMMITTED:
                return self._committed_revision(connection, request.owner, intent)
            project_revision = self._fence_owners(connection, request)
            require_no_group_execution(connection, request.owner.group_id)
            self._require_current_mapping_selection(connection, request)
            self._require_group_revision(connection, request)
            revision = CompanyGroupDraftRevision(
                request, manifest, intent.actor, utc_now()
            )
            self._insert_revision(connection, revision)
            self.foundation._advance_project(
                connection,
                request.owner.project_id,
                project_revision,
                revision.created_at,
            )
            self.foundation._insert_event(
                connection,
                project_id=request.owner.project_id,
                aggregate_kind=_OWNER_KIND,
                aggregate_id=request.owner.group_id,
                aggregate_revision=revision.revision,
                event_type="COMPANY_GROUP_DRAFT_SAVED",
                detail={
                    "operation_id": request.operation_id,
                    "revision_hash": revision.content_hash,
                },
                actor=actor,
                occurred_at=revision.created_at,
            )
            self.foundation._commit_intent(
                connection,
                request.operation_id,
                stage=_STAGE,
                result={
                    "group_id": request.owner.group_id,
                    "revision": revision.revision,
                    "revision_hash": revision.content_hash,
                },
            )
            return revision

    def get(
        self,
        project_id: str,
        group_id: str,
        *,
        revision: int | None = None,
    ) -> CompanyGroupDraftRevision:
        """Read one exact owner-qualified committed DRAFT, including past revisions."""
        require_uuid(project_id, "project_id")
        require_uuid(group_id, "group_id")
        if revision is not None:
            require_revision(revision)
        with self.database.connect(self.database.registry_path) as connection:
            ensure_migration_registry_schema(connection, self.database.registry_path)
            root = self._root(connection, group_id)
            if root is None or root[1] != project_id:
                raise MigrationNotFoundError("Company group draft not found")
            owner = CompanyGroupDraftOwner(*root[:5])
            current_revision = int(root[5])
            checked = self._revision(
                connection,
                owner,
                revision if revision is not None else current_revision,
            )
            intent = self._intent(connection, checked.request.operation_id)
            if intent is None:
                raise MigrationConflictError(
                    "Company group draft receipt is unavailable"
                )
            self._require_committed_receipt(intent, checked)
            if checked.revision > current_revision or (
                checked.revision == current_revision and checked.content_hash != root[6]
            ):
                raise MigrationConflictError(
                    "Company group draft root does not match its committed receipt"
                )
            return checked

    def require_review_edit_allowed(self, checked: CompanyGroupDraftRevision) -> None:
        """Read exact current live draft and execution fence before review work."""
        owner = checked.request.owner
        with self._transaction() as connection:
            require_no_pending_project_deletion(connection, owner.project_id)
            root = self._root(connection, owner.group_id)
            if (
                checked.request.archive_coordinator is not None
                or root is None
                or tuple(root[:7]) != (
                    owner.group_id, owner.project_id, owner.data_version_id,
                    owner.source_workspace_id, owner.destination_workspace_id,
                    checked.revision, checked.content_hash,
                )
            ):
                raise MigrationConflictError("The editable company review changed")
            self._require_current_mapping_selection(connection, checked.request)
            require_no_group_execution(connection, owner.group_id)

    def manifest_is_referenced(
        self, request: CompanyGroupDraftRequest, artifact_id: str
    ) -> bool:
        """Check unique caller-owned staging identity before discarding unpublished bytes."""
        require_uuid(artifact_id, "artifact_id")
        with self.database.connect(self.database.registry_path) as connection:
            ensure_migration_registry_schema(connection, self.database.registry_path)
            row = connection.execute(
                """SELECT revision_json, content_hash FROM company_transfer_group_revision
                    WHERE project_id = ? AND group_id = ? AND operation_id = ?""",
                [
                    request.owner.project_id,
                    request.owner.group_id,
                    request.operation_id,
                ],
            ).fetchone()
            if row is None:
                return False
            revision = self._decode(row)
            if revision.request != request:
                raise MigrationOperationReplayError(
                    "Company group draft operation changed"
                )
            return revision.manifest.artifact_id == artifact_id

    @staticmethod
    def decode_mapping_selection(intent: MigrationOperationIntent) -> CompanyMappingSelectionReceipt:
        receipt = CompanyMappingSelectionReceipt.from_dict(intent.result.get("mapping_selection"))
        request = receipt.request
        if (
            intent.owner_kind != _OWNER_KIND
            or intent.kind is not MigrationOperationKind.COMPANY_GROUP_MAPPING_SAVE
            or intent.state is not MigrationOperationState.COMMITTED
            or intent.stage != "GROUP_MAPPING_SELECTED"
            or intent.last_error
            or intent.owner_id != request.owner.group_id
            or intent.project_id != request.owner.project_id
            or intent.operation_id != request.operation_id
            or intent.request_hash != request.request_hash
            or intent.expected_revision != request.expected_revision
            or intent.actor != receipt.actor
            or intent.detail != {"mapping_request": request.to_dict()}
            or intent.result != {"mapping_selection": receipt.to_dict(), "receipt_hash": receipt.content_hash}
        ):
            raise MigrationConflictError("Stored company mapping selection receipt changed")
        return receipt

    def current_mapping_selection(
        self, connection: duckdb.DuckDBPyConnection, owner: CompanyGroupDraftOwner,
    ) -> CompanyMappingSelectionReceipt | None:
        """Resolve the latest exact selection for this accepted source owner."""
        group_id = company_mapping_group_id(owner.source_workspace_id)
        rows = self.foundation._rows(connection, """
            SELECT * FROM project_operation_intent
             WHERE project_id = ? AND owner_kind = ? AND owner_id = ?
               AND kind = 'COMPANY_GROUP_MAPPING_SAVE' AND state = 'COMMITTED'
             ORDER BY COALESCE(expected_revision, 0) DESC LIMIT 2
        """, [owner.project_id, _OWNER_KIND, group_id])
        receipts = tuple(self.decode_mapping_selection(self.foundation._intent_from_row(row)) for row in rows)
        if not receipts:
            return None
        current = receipts[0]
        if (
            current.request.owner.source_workspace_id != owner.source_workspace_id
            or current.request.owner.project_id != owner.project_id
            or current.request.owner.data_version_id != owner.data_version_id
            or current.request.owner.group_id != group_id
            or (current.revision == 1 and len(receipts) != 1)
            or (current.revision > 1 and (len(receipts) != 2 or receipts[1].revision != current.revision - 1))
        ):
            raise MigrationConflictError("Company mapping selection history changed")
        return current

    def _require_current_mapping_selection(self, connection: duckdb.DuckDBPyConnection, request: CompanyGroupDraftRequest) -> None:
        current = self.current_mapping_selection(connection, request.owner)
        if request.mapping_selection_receipt_hash != (current.content_hash if current else None) or (
            current is not None and (
                current.request.owner != request.owner
                or current.request.acceptance != request.acceptance
                or current.request.source_archive_coordinator != request.source_archive_coordinator
                or current.request.destination_organization_id != request.destination_organization_id
                or current.request.historical_database_scope_hash != request.historical_database_scope_hash
                or current.request.mapping_hash != request.mapping_hash
                or current.request.authority != request.authority
            )
        ):
            raise MigrationConflictError("The checked group draft does not match the current company mapping selection")

    def _intent(
        self, connection: duckdb.DuckDBPyConnection, operation_id: str
    ) -> MigrationOperationIntent | None:
        rows = self.foundation._rows(
            connection,
            "SELECT * FROM project_operation_intent WHERE operation_id = ?",
            [operation_id],
        )
        return self.foundation._intent_from_row(rows[0]) if rows else None

    @staticmethod
    def _require_intent(
        intent: MigrationOperationIntent,
        request: CompanyGroupDraftRequest,
        actor: Actor,
    ) -> None:
        if (
            intent.operation_id != request.operation_id
            or intent.owner_kind != _OWNER_KIND
            or intent.owner_id != request.owner.group_id
            or intent.project_id != request.owner.project_id
            or intent.kind is not MigrationOperationKind.COMPANY_GROUP_DRAFT_SAVE
            or intent.request_hash != request.request_hash
            or intent.expected_revision != request.expected_revision
            or canonical_json(intent.detail)
            != canonical_json({"draft_request": request.to_dict()})
            or intent.actor.issuer != actor.identity.issuer
            or intent.actor.subject_id != actor.identity.subject_id
            or intent.state is MigrationOperationState.FAILED
        ):
            raise MigrationOperationReplayError(
                "Company group draft operation has different meaning"
            )

    @staticmethod
    def _root(connection: duckdb.DuckDBPyConnection, group_id: str) -> tuple | None:
        return connection.execute(
            """SELECT group_id, project_id, data_version_id, source_workspace_id,
                      destination_workspace_id, revision, revision_hash
                 FROM company_transfer_group WHERE group_id = ? AND state = 'DRAFT'""",
            [group_id],
        ).fetchone()

    def _require_group_revision(
        self,
        connection: duckdb.DuckDBPyConnection,
        request: CompanyGroupDraftRequest,
    ) -> None:
        root = self._root(connection, request.owner.group_id)
        if request.expected_revision is None:
            if root is not None:
                raise MigrationConflictError("Company group draft already exists")
            self.foundation._assert_identity_available(
                connection, request.owner.group_id
            )
        elif (
            root is None
            or CompanyGroupDraftOwner(*root[:5]) != request.owner
            or root[5] != request.expected_revision
        ):
            raise MigrationConflictError(
                "Company group draft revision or ownership changed; reload"
            )

    def _revision(
        self,
        connection: duckdb.DuckDBPyConnection,
        owner: CompanyGroupDraftOwner,
        number: int,
    ) -> CompanyGroupDraftRevision:
        row = connection.execute(
            """SELECT revision_json, content_hash FROM company_transfer_group_revision
                 WHERE group_id = ? AND project_id = ? AND data_version_id = ? AND revision = ?""",
            [owner.group_id, owner.project_id, owner.data_version_id, number],
        ).fetchone()
        if row is None:
            raise MigrationNotFoundError("Company group draft revision not found")
        result = self._decode(row)
        if result.request.owner != owner or result.revision != number:
            raise MigrationConflictError(
                "Company group draft revision ownership changed"
            )
        return result

    @staticmethod
    def _decode(row: tuple) -> CompanyGroupDraftRevision:
        try:
            result = CompanyGroupDraftRevision.from_dict(json.loads(row[0]))
            if result.content_hash != row[1]:
                raise ValueError("integrity")
            return result
        except (TypeError, ValueError) as error:
            raise MigrationConflictError(
                "Stored company group draft receipt changed"
            ) from error

    def _committed_revision(
        self,
        connection: duckdb.DuckDBPyConnection,
        owner: CompanyGroupDraftOwner,
        intent: MigrationOperationIntent,
    ) -> CompanyGroupDraftRevision:
        result = self._revision(connection, owner, (intent.expected_revision or 0) + 1)
        self._require_committed_receipt(intent, result)
        return result

    @staticmethod
    def _require_committed_receipt(
        intent: MigrationOperationIntent, revision: CompanyGroupDraftRevision
    ) -> None:
        require_group_draft_intent(intent, revision)

    def _insert_revision(
        self,
        connection: duckdb.DuckDBPyConnection,
        revision: CompanyGroupDraftRevision,
    ) -> None:
        request = revision.request
        owner = request.owner
        stamp = revision.created_at.isoformat()
        if request.expected_revision is None:
            connection.execute(
                "INSERT INTO company_transfer_group_identity VALUES (?, ?)",
                [owner.group_id, owner.project_id],
            )
            connection.execute(
                """INSERT INTO company_transfer_group VALUES (?, ?, ?, ?, ?, 'DRAFT', ?, ?, ?, ?)""",
                [
                    owner.group_id,
                    owner.project_id,
                    owner.data_version_id,
                    owner.source_workspace_id,
                    owner.destination_workspace_id,
                    revision.revision,
                    revision.content_hash,
                    stamp,
                    stamp,
                ],
            )
        else:
            changed = connection.execute(
                """UPDATE company_transfer_group SET revision = ?, revision_hash = ?, updated_at = ?
                     WHERE group_id = ? AND project_id = ? AND revision = ? AND state = 'DRAFT'
                     RETURNING group_id""",
                [
                    revision.revision,
                    revision.content_hash,
                    stamp,
                    owner.group_id,
                    owner.project_id,
                    request.expected_revision,
                ],
            ).fetchone()
            if changed != (owner.group_id,):
                raise MigrationConflictError(
                    "Company group draft revision changed concurrently"
                )
        connection.execute(
            "INSERT INTO company_transfer_group_revision VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                owner.group_id,
                revision.revision,
                owner.project_id,
                owner.data_version_id,
                request.operation_id,
                canonical_json(revision.to_dict()),
                revision.content_hash,
            ],
        )

    def require_archive_draft_owner(self, request: CompanyGroupDraftRequest):
        if not isinstance(request.acceptance, CompanyArchiveSourceAcceptanceReceipt):
            raise MigrationConflictError("Company draft archive owner is unavailable")
        coordinator = self.foundation.require_archive_restore_coordinator(request.acceptance)
        if coordinator != request.source_archive_coordinator:
            raise MigrationConflictError("Company draft archive coordinator changed")
        return coordinator

    def _fence_owners(
        self, connection: duckdb.DuckDBPyConnection, request: CompanyGroupControlRequest
    ) -> int:
        owner = request.owner
        project = connection.execute(
            """UPDATE migration_project SET optimistic_revision = optimistic_revision
                 WHERE project_id = ? AND status IN ('DRAFT', 'ACTIVE')
                 RETURNING optimistic_revision""",
            [owner.project_id],
        ).fetchone()
        if project is None:
            raise MigrationConflictError(
                "The company group Project is no longer editable"
            )
        self._fence_accepted_source(connection, request)
        destination = connection.execute(
            """UPDATE migration_workspace SET optimistic_revision = optimistic_revision
                   WHERE workspace_id = ? AND project_id = ? AND data_version_id = ? AND state = 'OPEN'
                   RETURNING migration_run_id""",
            [owner.destination_workspace_id, owner.project_id, owner.data_version_id],
        ).fetchone()
        if (
            destination is None
            or connection.execute(
                """SELECT migration_run_id FROM migration_run WHERE migration_run_id = ? AND project_id = ?
                 AND data_version_id = ? AND state IN ('DRAFT', 'READY')""",
                [destination[0], owner.project_id, owner.data_version_id],
            ).fetchone()
            is None
        ):
            raise MigrationConflictError(
                "Company group destination setup workspace changed"
            )
        authority = request.authority
        try:
            DuckDbOdooDatabaseBindingRepository.fence_current_binding(
                connection,
                workspace_id=owner.destination_workspace_id,
                project_id=owner.project_id,
                role=OdooDatabaseBindingRole.DESTINATION,
                scope_hash=authority.destination_scope_hash,
                organization_id=request.destination_organization_id,
                expected_binding_hash=authority.destination_binding_hash,
                expected_generation_hash=authority.destination_generation_hash,
            )
        except OdooDatabaseGenerationConflict as error:
            raise MigrationConflictError(
                "Company group destination database generation changed"
            ) from error
        return int(project[0])

    def _fence_accepted_source(
        self, connection: duckdb.DuckDBPyConnection, request: CompanyGroupControlRequest
    ) -> None:
        owner = request.owner
        receipt = request.acceptance
        row = connection.execute(
            """UPDATE data_version SET optimistic_revision = optimistic_revision
                 WHERE data_version_id = ? AND project_id = ? AND state = 'FROZEN'
                   AND source_package_hash = ? AND optimistic_revision = ?
                   RETURNING frozen_at""",
            [
                owner.data_version_id,
                owner.project_id,
                receipt.package_hash,
                receipt.expected_data_version_revision + 1,
            ],
        ).fetchone()
        intent = self._intent(connection, receipt.operation_id)
        if (
            row is None
            or intent is None
            or (
                intent.state is not MigrationOperationState.COMMITTED
                or intent.stage != "SOURCE_PACKAGE_FROZEN"
                or intent.last_error
                or receipt.require_intent(intent) != datetime.fromisoformat(str(row[0]))
            )
        ):
            raise MigrationConflictError(
                "Company group accepted source receipt changed"
            )
        if isinstance(receipt, CompanyArchiveSourceAcceptanceReceipt):
            coordinator = self.foundation.require_archive_restore_coordinator_in_transaction(connection, receipt)
            if (
                request.source_archive_coordinator != coordinator
                or owner.source_workspace_id != coordinator.workspace_id
                or owner.destination_workspace_id != coordinator.workspace_id
            ):
                raise MigrationConflictError("Company group archive coordinator changed")
            return
        if (
            connection.execute(
                "SELECT workspace_id FROM migration_workspace WHERE workspace_id = ? AND project_id = ? AND data_version_id = ?",
                [owner.source_workspace_id, owner.project_id, owner.data_version_id],
            ).fetchone()
            is None
        ):
            raise MigrationConflictError("Company group source workspace changed")
        binding = connection.execute(
            """SELECT binding_json, content_hash FROM odoo_workspace_database_binding
                 WHERE workspace_id = ? AND project_id = ? AND organization_id = ?
                   AND role = 'SOURCE' AND scope_hash = ? AND generation_hash = ?""",
            [
                owner.source_workspace_id,
                owner.project_id,
                receipt.organization_id,
                receipt.database_scope_hash,
                receipt.generation_hash,
            ],
        ).fetchone()
        if (
            binding is None
            or binding[1] != receipt.source_binding_hash
            or OdooDatabaseBinding.from_json(binding[0]).content_hash
            != receipt.source_binding_hash
        ):
            raise MigrationConflictError(
                "Company group historical source binding changed"
            )
