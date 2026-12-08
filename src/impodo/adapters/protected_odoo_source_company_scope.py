"""Use the encrypted Project evidence owner for exact Odoo source choices."""

from impodo.domain.odoo.source_company_scope import (
    OdooSourceCompanyScope,
    OdooSourceCompanyScopeReference,
)
from impodo.domain.project.foundation import MigrationFoundationError

from .protected_project_evidence_store import ProtectedProjectEvidenceStore

_KIND = "odoo-source-company-scopes"


class ProtectedOdooSourceCompanyScopeStore:
    """Keep the exact company choice in the existing protected Project store."""

    def __init__(self, evidence: ProtectedProjectEvidenceStore) -> None:
        self._evidence = evidence

    def put(self, scope: OdooSourceCompanyScope) -> OdooSourceCompanyScopeReference:
        """Encrypt the candidate before returning its immutable reference."""
        logical_hash = scope.content_hash
        try:
            stored = self._evidence.put_artifact(
                scope.project_id,
                artifact_kind=_KIND,
                artifact_id=scope.data_version_id,
                logical_hash=logical_hash,
                payload=scope.to_protected_json().encode("utf-8"),
                publish_once=scope.archive_origin is not None,
            )
        except Exception as error:
            raise MigrationFoundationError(
                "The source company choice could not be saved. Try again."
            ) from error
        return OdooSourceCompanyScopeReference(
            logical_hash, stored.artifact_hash, scope.archive_origin,
        )

    def read(
        self,
        project_id: str,
        data_version_id: str,
        reference: OdooSourceCompanyScopeReference,
    ) -> OdooSourceCompanyScope:
        """Authenticate the bytes, their owner, and the exact logical scope."""
        try:
            raw = self._evidence.read(
                project_id,
                storage_key=self._evidence.artifact_storage_key(
                    project_id,
                    artifact_kind=_KIND,
                    artifact_id=data_version_id,
                    logical_hash=reference.logical_hash,
                ),
                logical_hash=reference.logical_hash,
                expected_artifact_hash=reference.artifact_hash,
            )
            scope = OdooSourceCompanyScope.from_protected_json(raw.decode("utf-8"))
            if (
                scope.project_id != project_id
                or scope.data_version_id != data_version_id
                or scope.content_hash != reference.logical_hash
                or scope.archive_origin != reference.archive_origin
            ):
                raise ValueError("Invalid scope owner or hash")
        except Exception as error:
            raise MigrationFoundationError(
                "The saved source company choice is unavailable or changed. Choose the companies again."
            ) from error
        return scope
