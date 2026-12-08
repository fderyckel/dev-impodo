"""Own exact group archive import reservations and immutable receiving receipts."""

from __future__ import annotations

from dataclasses import asdict
from uuid import UUID, uuid5

from impodo.application.data_version.company_acceptance_receipt import (
    CompanyArchiveSourceAcceptanceReceipt,
)
from impodo.application.data_version.company_archive_coordinator import (
    CompanyArchiveRestoreCoordinator,
)
from impodo.application.odoo_saved_company_archive import (
    RetainedCompanyArchiveImport,
    VerifiedCompanyArchive,
)
from impodo.domain.data_version.models import (
    DataVersion,
    DataVersionPurpose,
    DataVersionState,
)
from impodo.domain.odoo.source_company_scope import CompanyArchiveSourceOrigin
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
    require_revision,
    require_uuid,
    utc_now,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import Actor

from .foundation_repository_mixin import FoundationRepositoryMixin
from .project_evidence_fences import (
    fence_project_evidence_mutation,
    require_no_pending_project_deletion,
)

_KIND = MigrationOperationKind.COMPANY_ARCHIVE_IMPORT
_OWNER = "COMPANY_ARCHIVE_IMPORT"
_STAGE = "ARCHIVE_EVIDENCE_RETAINED"


def _detail(verified: VerifiedCompanyArchive) -> dict[str, object]:
    return {"origin": "ENCRYPTED_ARCHIVE", "verified": asdict(verified)}


def _request_hash(project_id: str, verified: VerifiedCompanyArchive) -> str:
    return content_hash({"project_id": project_id, **_detail(verified)})


def _decode(intent: MigrationOperationIntent) -> RetainedCompanyArchiveImport:
    """An imported root must never be interpreted as a live source binding."""
    try:
        payload = intent.result["archive"]
        if not isinstance(payload, dict):
            raise TypeError("Invalid archive receipt")
        verified_data = payload["verified"]
        if not isinstance(verified_data, dict):
            raise TypeError("Invalid verified archive receipt")
        verified = VerifiedCompanyArchive(
            **{
                **verified_data,
                "row_counts": tuple(
                    tuple(pair) for pair in verified_data["row_counts"]
                ),
            }
        )
        result = RetainedCompanyArchiveImport(**{**payload, "verified": verified})
        if (
            intent.kind is not _KIND
            or intent.owner_kind != _OWNER
            or intent.operation_id != result.import_id
            or intent.owner_id != result.import_id
            or intent.project_id != result.project_id
            or intent.expected_revision is not None
            or intent.state is not MigrationOperationState.COMMITTED
            or intent.stage != _STAGE
            or intent.last_error
            or intent.request_hash != _request_hash(result.project_id, verified)
            or canonical_json(intent.detail) != canonical_json(_detail(verified))
            or canonical_json(intent.result)
            != canonical_json(
                {"archive": asdict(result), "content_hash": result.content_hash}
            )
        ):
            raise ValueError("Invalid retained company archive receipt")
        return result
    except (KeyError, TypeError, ValueError) as error:
        raise MigrationFoundationError(
            "Retained company archive receipt is invalid"
        ) from error


class FoundationCompanyArchiveImports(FoundationRepositoryMixin):
    """Pin the receiving Project before artifact work without creating a source DataVersion."""

    def reserve_company_archive_import(
        self,
        project_id: str,
        verified: VerifiedCompanyArchive,
        *,
        actor: Actor,
    ) -> RetainedCompanyArchiveImport | None:
        """Return a completed exact replay or reserve the independent import owner."""
        project_id = require_uuid(project_id, "project_id")
        with self._registry_transactions.transaction() as connection:
            intent = self._reserve_company_archive(
                connection, project_id, verified, actor=actor
            )
            if intent.state is MigrationOperationState.COMMITTED:
                return _decode(intent)
            return None

    def _reserve_company_archive(self, connection, project_id, verified, *, actor):
        require_no_pending_project_deletion(connection, project_id)
        fence_project_evidence_mutation(connection, project_id)
        if (
            connection.execute(
                "SELECT 1 FROM migration_project WHERE project_id = ? AND status IN ('DRAFT', 'ACTIVE')",
                [project_id],
            ).fetchone()
            is None
        ):
            raise MigrationConflictError(
                "Choose an open Project for retained company archive evidence"
            )
        import_id = verified.receiving_identity(project_id)
        intent = self._reserve_intent(
            operation_id=import_id,
            project_id=project_id,
            owner_kind=_OWNER,
            owner_id=import_id,
            kind=_KIND,
            request_hash=_request_hash(project_id, verified),
            expected_revision=None,
            detail=_detail(verified),
            actor=actor,
            connection=connection,
        )
        if (
            intent.owner_id != import_id
            or canonical_json(intent.detail) != canonical_json(_detail(verified))
            or intent.state
            not in (MigrationOperationState.PENDING, MigrationOperationState.COMMITTED)
        ):
            raise MigrationConflictError("Retained company archive reservation changed")
        return intent

    def commit_company_archive_import(
        self,
        candidate: RetainedCompanyArchiveImport,
        *,
        actor: Actor,
    ) -> RetainedCompanyArchiveImport:
        """Publish one complete candidate; an exact racing retry returns its winner."""
        with self._registry_transactions.transaction() as connection:
            intent = self._reserve_company_archive(
                connection,
                candidate.project_id,
                candidate.verified,
                actor=actor,
            )
            if intent.state is MigrationOperationState.COMMITTED:
                return _decode(intent)
            self._commit_intent(
                connection,
                intent.operation_id,
                stage=_STAGE,
                result={
                    "archive": asdict(candidate),
                    "content_hash": candidate.content_hash,
                },
            )
        return candidate

    def get_company_archive_import(
        self,
        project_id: str,
        import_id: str,
    ) -> RetainedCompanyArchiveImport:
        """Resolve only committed receiving-owner metadata, never a source authority."""
        project_id = require_uuid(project_id, "project_id")
        intent = self.get_operation_intent(require_uuid(import_id, "archive_import_id"))
        if intent.project_id != project_id:
            raise MigrationConflictError(
                "Retained company archive belongs to another Project"
            )
        return _decode(intent)

    def provision_company_archive_source(
        self,
        retained: RetainedCompanyArchiveImport,
        *,
        expected_project_revision: int,
        actor: Actor,
        resume_existing: bool = False,
    ) -> DataVersion:
        """Reserve a receiving DataVersion or explicitly resume the exact same import."""
        expected_project_revision = require_revision(
            expected_project_revision, "project_revision"
        )
        root_id = str(uuid5(UUID(retained.import_id), "archive-data-version"))
        operation_id = str(uuid5(UUID(retained.import_id), "archive-source-root"))
        create_id = str(uuid5(UUID(retained.import_id), "archive-data-version-create"))
        request = {
            "project_id": retained.project_id,
            "data_version_id": root_id,
            "archive_import_id": retained.import_id,
            "retained_import_hash": retained.content_hash,
            "expected_project_revision": expected_project_revision,
            "data_create_operation_id": create_id,
        }
        create_intent = None
        with self._registry_transactions.transaction() as connection:
            self._require_retained_archive_in_transaction(
                connection,
                retained.project_id,
                retained.import_id,
                retained.content_hash,
            )
            # Existing exact reservations already pin the Project. Replay
            # without a new sequence lookup, no-op Project write or reserve.
            rows = self._rows(
                connection,
                "SELECT * FROM project_operation_intent WHERE operation_id = ?",
                [operation_id],
            )
            if rows:
                intent = self._intent_from_row(rows[0])
                stored = self._require_archive_root_intent(intent, retained, root_id)
                if resume_existing:
                    # A browser repeat cannot keep the old Project revision
                    # across an interrupted upload or successful acceptance.
                    # The exact independently authenticated import and journal
                    # restore that original revision, never a fresh CAS.
                    if intent.expected_revision is None:
                        raise MigrationConflictError("The archive source reservation revision is unavailable")
                    expected_project_revision = require_revision(intent.expected_revision, "project_revision")
                    request["expected_project_revision"] = expected_project_revision
                if (
                    intent.request_hash != content_hash(request)
                    or intent.expected_revision != expected_project_revision
                    or intent.actor.issuer != actor.identity.issuer
                    or intent.actor.subject_id != actor.identity.subject_id
                ):
                    raise MigrationOperationReplayError(
                        "Operation identity was already used with different meaning"
                    )
            else:
                require_no_pending_project_deletion(connection, retained.project_id)
                fence_project_evidence_mutation(connection, retained.project_id)
                self._assert_workspace_revision(
                    connection, retained.project_id, expected_project_revision
                )
                if (
                    connection.execute(
                        "SELECT 1 FROM migration_project WHERE project_id = ? AND status IN ('DRAFT','ACTIVE')",
                        [retained.project_id],
                    ).fetchone()
                    is None
                ):
                    raise MigrationConflictError(
                        "Choose an open Project for retained company source"
                    )
                version_row = connection.execute(
                    "SELECT coalesce(max(version_number), 0) + 1 FROM data_version WHERE project_id = ?",
                    [retained.project_id],
                ).fetchone()
                if version_row is None:
                    raise MigrationConflictError(
                        "The receiving Project version number is unavailable"
                    )
                now = utc_now()
                candidate = DataVersion(
                    root_id,
                    retained.project_id,
                    int(version_row[0]),
                    None,
                    DataVersionPurpose.AUTHORING,
                    DataVersionState.DRAFT,
                    f"Imported company archive · version {retained.verified.version_number}",
                    "",
                    None,
                    1,
                    now,
                    now,
                )
                detail = {
                    **request,
                    "origin": "ENCRYPTED_ARCHIVE",
                    "data_version": self._data_version_dict(candidate),
                }
                intent = self._reserve_intent(
                    operation_id=operation_id,
                    project_id=retained.project_id,
                    owner_kind="DATA_VERSION",
                    owner_id=root_id,
                    kind=MigrationOperationKind.COMPANY_ARCHIVE_SOURCE_ROOT,
                    request_hash=content_hash(request),
                    expected_revision=expected_project_revision,
                    detail=detail,
                    actor=actor,
                    connection=connection,
                )
                stored = self._require_archive_root_intent(intent, retained, root_id)
            if intent.state is MigrationOperationState.PENDING:
                # Reserve and link the deterministic DataVersion in the same
                # registry transaction as the archive marker. Another project
                # edit may advance the revision after this phase, but cannot
                # leave a marker stranded without its exact registry owner.
                create_intent = self._reserve_intent(
                    operation_id=create_id,
                    project_id=retained.project_id,
                    owner_kind="DATA_VERSION",
                    owner_id=root_id,
                    kind=MigrationOperationKind.DATA_VERSION_CREATE,
                    request_hash=content_hash(request),
                    expected_revision=expected_project_revision,
                    detail={"data_version": self._data_version_dict(stored)},
                    actor=actor,
                    connection=connection,
                )
                if create_intent.state is MigrationOperationState.PENDING:
                    self._insert_data_version_in_transaction(
                        connection, stored, create_intent, actor,
                    )
        if intent.state is MigrationOperationState.COMMITTED:
            return self.get_data_version(root_id)
        if create_intent is None:
            raise MigrationConflictError("The receiving archive creation intent is unavailable")
        data = (
            self.get_data_version(root_id)
            if create_intent.state is MigrationOperationState.COMMITTED
            else self._complete_data_version_store(stored, create_intent)
        )
        if data.data_version_id != root_id or data.project_id != retained.project_id:
            raise MigrationConflictError(
                "The receiving archive DataVersion owner changed"
            )
        self._finish_pending_intent(
            operation_id,
            stage="ARCHIVE_DATA_VERSION_LINKED",
            result={"data_version_id": root_id},
        )
        return data

    def _require_retained_archive_in_transaction(
        self, connection, project_id: str, import_id: str, expected_hash: str
    ) -> RetainedCompanyArchiveImport:
        rows = self._rows(
            connection,
            "SELECT * FROM project_operation_intent WHERE operation_id = ?",
            [import_id],
        )
        if len(rows) != 1:
            raise MigrationConflictError("Retained archive import is unavailable")
        retained = _decode(self._intent_from_row(rows[0]))
        if retained.project_id != project_id or retained.content_hash != expected_hash:
            raise MigrationConflictError("The exact retained archive import changed")
        return retained

    def _require_archive_root_intent(
        self, intent, retained, data_version_id: str
    ) -> DataVersion:
        root_id = str(uuid5(UUID(retained.import_id), "archive-data-version"))
        create_id = str(uuid5(UUID(retained.import_id), "archive-data-version-create"))
        operation_id = str(uuid5(UUID(retained.import_id), "archive-source-root"))
        request = {
            "project_id": retained.project_id,
            "data_version_id": root_id,
            "archive_import_id": retained.import_id,
            "retained_import_hash": retained.content_hash,
            "expected_project_revision": intent.expected_revision,
            "data_create_operation_id": create_id,
        }
        stored = self._data_version_from_dict(
            self._stored_mapping(
                intent.detail.get("data_version"),
                "Archive DataVersion operation detail",
            )
        )
        if (
            intent.operation_id != operation_id
            or intent.owner_id != root_id
            or intent.project_id != retained.project_id
            or intent.owner_kind != "DATA_VERSION"
            or intent.kind is not MigrationOperationKind.COMPANY_ARCHIVE_SOURCE_ROOT
            or intent.request_hash != content_hash(request)
            or intent.state
            not in (MigrationOperationState.PENDING, MigrationOperationState.COMMITTED)
            or intent.last_error
            or (
                intent.state is MigrationOperationState.PENDING
                and (intent.stage != "INTENT_RESERVED" or intent.result)
            )
            or root_id != data_version_id
            or stored.data_version_id != root_id
            or stored.project_id != retained.project_id
            or stored.state is not DataVersionState.DRAFT
            or stored.source_package_hash is not None
            or stored.optimistic_revision != 1
            or canonical_json(intent.detail)
            != canonical_json(
                {
                    **request,
                    "origin": "ENCRYPTED_ARCHIVE",
                    "data_version": self._data_version_dict(stored),
                }
            )
            or (
                intent.state is MigrationOperationState.COMMITTED
                and (
                    intent.stage != "ARCHIVE_DATA_VERSION_LINKED"
                    or intent.result != {"data_version_id": root_id}
                )
            )
        ):
            raise MigrationConflictError(
                "The receiving archive DataVersion ownership changed"
            )
        return stored

    def require_archive_source_owner(
        self, project_id: str, data_version_id: str, origin: CompanyArchiveSourceOrigin,
    ) -> RetainedCompanyArchiveImport:
        """Read the exact receiver marker and retained archive, not a live Odoo scope."""
        with self.database.connect(self.registry_path) as connection:
            return self._require_archive_source_owner_in_transaction(
                connection, project_id, data_version_id, origin,
            )

    def _require_archive_source_owner_in_transaction(
        self, connection, project_id: str, data_version_id: str, origin: CompanyArchiveSourceOrigin,
    ) -> RetainedCompanyArchiveImport:
        retained, _, _ = self._archive_source_owner_in_transaction(
            connection, project_id, data_version_id, origin,
        )
        return retained

    def _archive_source_owner_in_transaction(
        self, connection, project_id: str, data_version_id: str, origin: CompanyArchiveSourceOrigin,
    ) -> tuple[RetainedCompanyArchiveImport, CompanyArchiveRestoreCoordinator | None, MigrationOperationState | None]:
        retained = self._require_retained_archive_in_transaction(
            connection, project_id, origin.import_id, origin.import_hash,
        )
        marker_id = str(uuid5(UUID(retained.import_id), "archive-source-root"))
        rows = self._rows(
            connection,
            "SELECT * FROM project_operation_intent WHERE operation_id = ?",
            [marker_id],
        )
        if len(rows) != 1:
            raise MigrationConflictError("The archive DataVersion owner is unavailable")
        intent = self._intent_from_row(rows[0])
        self._require_archive_root_intent(intent, retained, data_version_id)
        if intent.state is not MigrationOperationState.COMMITTED:
            raise MigrationConflictError("The archive DataVersion owner is not committed")
        if connection.execute(
            """SELECT EXISTS(SELECT 1 FROM migration_run WHERE data_version_id = ?)
                   OR EXISTS(SELECT 1 FROM migration_workspace WHERE data_version_id = ?)
                   OR EXISTS(SELECT 1 FROM project_operation_intent WHERE operation_id = ?)""",
            [data_version_id, data_version_id, CompanyArchiveRestoreCoordinator.identity(data_version_id, "operation")],
        ).fetchone() != (False,):
            coordinator, state = self._require_archive_coordinator_owner_in_transaction(
                connection, project_id, data_version_id, origin,
            )
            return retained, coordinator, state
        return retained, None, None

    def _fence_archive_company_source(
        self, connection, receipt: CompanyArchiveSourceAcceptanceReceipt
    ) -> None:
        """Prove local archive ownership without manufacturing source database authority."""
        self._require_archive_source_owner_in_transaction(
            connection, receipt.project_id, receipt.data_version_id, receipt.archive_origin,
        )
        require_no_pending_project_deletion(connection, receipt.project_id)
        fence_project_evidence_mutation(connection, receipt.project_id)
