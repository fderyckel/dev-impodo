"""Retain group archive members under independent receiving Project encryption."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4, uuid5

from impodo.adapters.odoo_saved_data_package import (
    SavedOdooPackageContents,
    SavedOdooPackageManifest,
    SavedOdooPackageMember,
)
from impodo.adapters.protected_project_evidence_store import (
    MAX_PROJECT_EVIDENCE_BYTES,
    ProtectedProjectEvidenceStore,
)
from impodo.application.data_version.company_source_projection import (
    ArchivedCompanySourceProjection,
)
from impodo.application.odoo_saved_company_archive import (
    RetainedCompanyArchiveImport,
    RetainedCompanyArchiveMaterial,
    VerifiedCompanyArchive,
)
from impodo.domain.odoo.company_source_projection import (
    CompanyContextRecord,
    CompanyLogicalRecord,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    require_hash,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import Actor

from .migration_foundation_repository import MigrationFoundationRepository
from .odoo_saved_company_archive import (
    open_verified_company_archive,
    project_retained_archive_contents,
    retained_archive_source_material,
    verify_company_archive_contents,
)

_KIND = "odoo-company-archive-imports"
_CHUNK = MAX_PROJECT_EVIDENCE_BYTES // 2
_ENCRYPTION_OVERHEAD = 36


def _digest(raw: bytes) -> str:
    return "sha256:" + sha256(raw).hexdigest()


def _require(condition: bool) -> None:
    if not condition:
        raise MigrationFoundationError(
            "Retained company archive evidence is incomplete or changed"
        )


def _chunk_id(attempt_id: str, index: int, ordinal: int) -> str:
    return str(uuid5(UUID(attempt_id), f"archive-member:{index}:{ordinal}"))


class OdooSavedCompanyArchiveImporter:
    """Publish one independent encrypted evidence owner; no source/run admission."""

    def __init__(
        self,
        repository: MigrationFoundationRepository,
        evidence: ProtectedProjectEvidenceStore,
    ) -> None:
        self.repository = repository
        self.evidence = evidence

    def retain(
        self,
        project_id: str,
        path: Path,
        *,
        password: str,
        actor: Actor,
        cancellation: CancellationProbe | None,
    ) -> RetainedCompanyArchiveImport:
        """Verify before reservation; keep uncertain or interrupted candidates protected."""
        with open_verified_company_archive(
            path, password=password, cancellation=cancellation
        ) as (contents, verified):
            require_not_cancelled(cancellation)
            existing = self.repository.reserve_company_archive_import(
                project_id, verified, actor=actor
            )
            if existing is not None:
                return self._reopen(existing, cancellation)
            staged: list[tuple[str, str, str]] = []
            try:
                candidate = self._stage(
                    project_id, contents, verified, staged, cancellation
                )
                require_not_cancelled(cancellation)
                self._reopen(candidate, cancellation)
            except BaseException:
                # Attempt-qualified identities cannot overlap another writer's
                # publication. No commit was attempted yet.
                self._discard(project_id, staged)
                raise
            # Do not discard on a failed/unknown commit reply. The durable
            # receipt may already reference these exact protected bytes.
            admitted = self.repository.commit_company_archive_import(
                candidate, actor=actor
            )
            if admitted != candidate:
                self._discard(project_id, staged)
                return self._reopen(admitted, cancellation)
            return admitted

    def reopen(
        self,
        project_id: str,
        import_id: str,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None,
    ) -> RetainedCompanyArchiveImport:
        """Only the application service can authorize this Project evidence read."""
        del actor
        return self._reopen(
            self.repository.get_company_archive_import(project_id, import_id),
            cancellation,
        )

    def scan(
        self,
        project_id: str,
        import_id: str,
        *,
        actor: Actor,
        expected_import_hash: str,
        consume_logical: Callable[[CompanyLogicalRecord], None] | None,
        consume_context: Callable[[CompanyContextRecord, int], None] | None,
        cancellation: CancellationProbe | None,
    ) -> ArchivedCompanySourceProjection:
        """Authenticate the committed receiving owner around one offline row scan."""
        del actor  # Application policy owns the receiving Project authorization.
        require_not_cancelled(cancellation)
        require_hash(expected_import_hash, "retained_import_hash")
        retained = self.repository.get_company_archive_import(project_id, import_id)
        if retained.content_hash != expected_import_hash:
            raise MigrationConflictError(
                "Review the exact retained company archive before projecting data"
            )
        with self._materialize(retained, cancellation) as contents:
            projection = project_retained_archive_contents(
                contents,
                retained,
                consume_logical=consume_logical,
                consume_context=consume_context,
                cancellation=cancellation,
            )
        require_not_cancelled(cancellation)
        if (
            self.repository.get_company_archive_import(project_id, import_id)
            != retained
        ):
            raise MigrationConflictError(
                "Retained company archive changed during projection"
            )
        require_not_cancelled(cancellation)
        return projection

    @contextmanager
    def open_source(
        self, project_id: str, import_id: str, *, actor: Actor,
        expected_import_hash: str, cancellation: CancellationProbe | None,
    ) -> Iterator[RetainedCompanyArchiveMaterial]:
        """Retain only one verified materialization for a receiving source operation."""
        del actor
        require_not_cancelled(cancellation)
        require_hash(expected_import_hash, "retained_import_hash")
        retained = self.repository.get_company_archive_import(project_id, import_id)
        if retained.content_hash != expected_import_hash:
            raise MigrationConflictError("Review the exact retained company archive before accepting it")
        with self._materialize(retained, cancellation) as contents:
            yield retained_archive_source_material(contents, retained, cancellation=cancellation)
        require_not_cancelled(cancellation)
        if self.repository.get_company_archive_import(project_id, import_id) != retained:
            raise MigrationConflictError("Retained company archive changed during acceptance")

    def _put(self, project_id, artifact_id, raw, staged):
        logical_hash = _digest(raw)
        item = self.evidence.put_artifact(
            project_id,
            artifact_kind=_KIND,
            artifact_id=artifact_id,
            logical_hash=logical_hash,
            payload=raw,
        )
        _require(item.size_bytes == len(raw) + _ENCRYPTION_OVERHEAD)
        staged.append((artifact_id, logical_hash, item.artifact_hash))
        return {
            "plaintext_hash": logical_hash,
            "artifact_hash": item.artifact_hash,
            "size_bytes": len(raw),
        }

    def _discard(self, project_id, staged):
        for artifact_id, logical_hash, artifact_hash in reversed(staged):
            self.evidence.discard_unpublished_artifact(
                project_id,
                artifact_kind=_KIND,
                artifact_id=artifact_id,
                logical_hash=logical_hash,
                expected_artifact_hash=artifact_hash,
            )

    def _stage(
        self,
        project_id: str,
        contents: SavedOdooPackageContents,
        verified: VerifiedCompanyArchive,
        staged,
        cancellation,
    ):
        attempt_id = str(uuid4())
        members = []
        encrypted_bytes = 0
        for index, member in enumerate(contents.manifest.members):
            chunks = []
            digest = sha256()
            size = 0
            with contents.path(member.name).open("rb") as source:
                while raw := source.read(_CHUNK):
                    require_not_cancelled(cancellation)
                    digest.update(raw)
                    size += len(raw)
                    _require(size <= member.size_bytes)
                    chunks.append(
                        self._put(
                            project_id,
                            _chunk_id(attempt_id, index, len(chunks)),
                            raw,
                            staged,
                        )
                    )
                    encrypted_bytes += len(raw) + _ENCRYPTION_OVERHEAD
            _require(
                size == member.size_bytes
                and "sha256:" + digest.hexdigest() == member.sha256
            )
            members.append(chunks)
        manifest = canonical_json(
            {
                "contract_version": 1,
                "project_id": project_id,
                "import_id": verified.receiving_identity(project_id),
                "attempt_id": attempt_id,
                "original_transport": contents.manifest.to_dict(),
                "member_chunks": members,
            }
        ).encode()
        require_not_cancelled(cancellation)
        pointer = self._put(project_id, attempt_id, manifest, staged)
        return RetainedCompanyArchiveImport(
            project_id,
            verified.receiving_identity(project_id),
            verified,
            attempt_id,
            pointer["plaintext_hash"],
            pointer["artifact_hash"],
            encrypted_bytes + len(manifest) + _ENCRYPTION_OVERHEAD,
        )

    def _read(self, project_id, artifact_id, logical_hash, artifact_hash) -> bytes:
        require_hash(logical_hash, "archive_plaintext_hash")
        require_hash(artifact_hash, "archive_artifact_hash")
        storage_key = self.evidence.artifact_storage_key(
            project_id,
            artifact_kind=_KIND,
            artifact_id=artifact_id,
            logical_hash=logical_hash,
        )
        raw = self.evidence.read(
            project_id,
            storage_key=storage_key,
            logical_hash=logical_hash,
            expected_artifact_hash=artifact_hash,
        )
        _require(_digest(raw) == logical_hash)
        return raw

    @contextmanager
    def _materialize(self, record, cancellation) -> Iterator[SavedOdooPackageContents]:
        raw = self._read(
            record.project_id,
            record.manifest_artifact_id,
            record.manifest_logical_hash,
            record.manifest_artifact_hash,
        )
        manifest = json.loads(raw)
        _require(
            canonical_json(manifest).encode() == raw
            and set(manifest)
            == {
                "contract_version",
                "project_id",
                "import_id",
                "attempt_id",
                "original_transport",
                "member_chunks",
            }
        )
        _require(
            type(manifest["contract_version"]) is int
            and manifest["contract_version"] == 1
            and manifest["project_id"] == record.project_id
            and manifest["import_id"] == record.import_id
            and manifest["attempt_id"] == record.manifest_artifact_id
        )
        transport = manifest["original_transport"]
        original = SavedOdooPackageManifest(
            package_id=transport["package_id"],
            created_at=datetime.fromisoformat(transport["created_at"]),
            members=tuple(
                SavedOdooPackageMember(**member) for member in transport["members"]
            ),
            contract_version=transport["contract_version"],
        )
        _require(
            original.to_dict() == transport
            and content_hash(transport) == record.verified.package_hash
        )
        group_chunks = manifest["member_chunks"]
        _require(
            isinstance(group_chunks, list)
            and len(group_chunks) == len(original.members)
        )
        encrypted_bytes = len(raw) + _ENCRYPTION_OVERHEAD
        with tempfile.TemporaryDirectory(prefix="impodo-retained-group-") as directory:
            members = []
            for index, (member, chunks) in enumerate(
                zip(original.members, group_chunks, strict=True)
            ):
                _require(
                    isinstance(chunks, list)
                    and len(chunks) == (member.size_bytes + _CHUNK - 1) // _CHUNK
                )
                path = Path(directory) / f"member-{index}"
                digest = sha256()
                size = 0
                with path.open("xb") as output:
                    path.chmod(0o600)
                    for ordinal, chunk in enumerate(chunks):
                        require_not_cancelled(cancellation)
                        _require(
                            set(chunk)
                            == {"plaintext_hash", "artifact_hash", "size_bytes"}
                        )
                        expected_size = min(_CHUNK, member.size_bytes - size)
                        _require(
                            type(chunk["size_bytes"]) is int
                            and chunk["size_bytes"] == expected_size
                        )
                        piece = self._read(
                            record.project_id,
                            _chunk_id(record.manifest_artifact_id, index, ordinal),
                            chunk["plaintext_hash"],
                            chunk["artifact_hash"],
                        )
                        _require(len(piece) == expected_size)
                        digest.update(piece)
                        output.write(piece)
                        size += len(piece)
                        encrypted_bytes += len(piece) + _ENCRYPTION_OVERHEAD
                _require(
                    size == member.size_bytes
                    and "sha256:" + digest.hexdigest() == member.sha256
                )
                members.append((member.name, path))
            _require(encrypted_bytes == record.encrypted_bytes)
            yield SavedOdooPackageContents(original, tuple(members))

    def _reopen(self, record, cancellation):
        require_not_cancelled(cancellation)
        with self._materialize(record, cancellation) as contents:
            _require(
                verify_company_archive_contents(contents, cancellation)
                == record.verified
            )
        return record
