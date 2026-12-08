"""Use the shared encrypted saved Odoo envelope for exact group evidence.

The group metadata variant describes one immutable version, not the sender's
registry, encryption keys, credentials or destination approval. The offline
reader authenticates the original typed capture with the same verifier as a
live-installation reopen. It cannot bind a current source or publish a root.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from impodo.adapters.odoo_saved_data_package import (
    SAVED_ODOO_PACKAGE_MAX_MEMBER_BYTES,
    SAVED_ODOO_PACKAGE_MAX_MEMBERS,
    SAVED_ODOO_PACKAGE_MAX_TOTAL_BYTES,
    SavedOdooPackageContents,
    read_saved_odoo_package,
    write_saved_odoo_package,
)
from impodo.adapters.protected_odoo_company_capture import (
    ProtectedOdooCompanyCaptureStore,
    decode_company_page,
    decode_company_schema,
)
from impodo.adapters.protected_project_evidence_store import MAX_PROJECT_EVIDENCE_BYTES
from impodo.application.data_version.company_acceptance_receipt import (
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_source_projection import (
    ArchivedCompanySourceProjection,
    ArchivedCompanySourceProjectionReceipt,
    CompanySourceProjection,
    CompanySourceProjectionReceipt,
    project_company_capture_rows,
)
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    SourcePackageDataset,
    SourcePackageOrigin,
    SourcePackageState,
)
from impodo.application.odoo_saved_company_archive import (
    RetainedCompanyArchiveImport,
    RetainedCompanyArchiveMaterial,
    VerifiedCompanyArchive,
)
from impodo.application.odoo_saved_company_data_service import (
    RetainedCompanyCapture,
    require_retained_company_projection,
)
from impodo.application.shared.artifacts import DataVersionSourceArtifactStore
from impodo.domain.data_version.models import DataVersion
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_MANIFEST_KEY,
    CompanyCaptureFact,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.odoo.company_source_projection import (
    CompanyContextRecord,
    CompanyLogicalRecord,
)
from impodo.domain.odoo.source_company_scope import (
    OdooSourceCompanyScope,
    OdooSourceCompanyScopeReference,
)
from impodo.domain.odoo_saved_company_data import (
    SavedOdooCompanyConfiguration,
    SavedOdooCompanyDataVersion,
)
from impodo.domain.odoo_saved_data import (
    SAVED_ODOO_COMPANY_SET_KIND,
    SavedOdooDataDefinition,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.source_binding import source_binding_from_dict
from impodo.domain.workspace.contracts import SourceDatasetColumn
from impodo.domain.workspace.errors import WorkspaceError

from .odoo_saved_data_archive_payload import (
    ARCHIVE_METADATA_VERSION,
    MAX_ARCHIVE_METADATA_BYTES,
)

_METADATA = "metadata/source.json"


def _require(condition: bool) -> None:
    if not condition:
        raise MigrationFoundationError(
            "Saved company archive evidence is incomplete or changed"
        )


def _package_payload(package: DataVersionSourcePackage) -> dict[str, object]:
    if package.odoo_company_scope is None or package.company_acceptance is None:
        raise MigrationFoundationError(
            "Saved company archive source acceptance is unavailable"
        )
    return {
        "data_version_id": package.data_version_id,
        "project_id": package.project_id,
        "revision": package.revision,
        "origin": package.origin,
        "state": package.state,
        "updated_at": package.updated_at,
        "frozen_at": package.frozen_at,
        "odoo_company_scope": package.odoo_company_scope.to_dict(),
        "company_acceptance": package.company_acceptance.to_dict(),
        "datasets": [dataset.to_dict() for dataset in package.datasets],
    }


def _dataset(payload: dict[str, Any]) -> SourcePackageDataset:
    dataset = SourcePackageDataset(
        **{
            **payload,
            "source_file_ids": tuple(payload["source_file_ids"]),
            "source": source_binding_from_dict(payload["source"]),
            "columns": tuple(
                SourceDatasetColumn(**column) for column in payload["columns"]
            ),
        }
    )
    _require(canonical_json(dataset.to_dict()) == canonical_json(payload))
    return dataset


def _decode_package(payload: dict[str, Any]) -> DataVersionSourcePackage:
    package = DataVersionSourcePackage(
        **{
            **payload,
            "origin": SourcePackageOrigin(payload["origin"]),
            "state": SourcePackageState(payload["state"]),
            "updated_at": datetime.fromisoformat(payload["updated_at"]),
            "frozen_at": datetime.fromisoformat(payload["frozen_at"]),
            "odoo_company_scope": OdooSourceCompanyScopeReference(
                **payload["odoo_company_scope"]
            ),
            "company_acceptance": CompanySourceAcceptanceReceipt.from_dict(
                payload["company_acceptance"]
            ),
            "datasets": tuple(_dataset(item) for item in payload["datasets"]),
            "files": (),
            "catalogs": (),
            "configurations": (),
        }
    )
    _require(canonical_json(_package_payload(package)) == canonical_json(payload))
    return package


def _manifest(dataset: SourcePackageDataset) -> OdooCompanyCaptureManifest:
    return OdooCompanyCaptureManifest.from_dict(
        dataset.manifest[COMPANY_CAPTURE_MANIFEST_KEY]
    )


def _names(
    index: int, manifest: OdooCompanyCaptureManifest
) -> tuple[str, str, tuple[str, ...]]:
    return (
        f"payload/model-{index}.parquet",
        f"payload/model-{index}.schema.json",
        tuple(
            f"payload/model-{index}.page-{page}.parquet"
            for page in range(len(manifest.pages))
        ),
    )


def _member_names(package: DataVersionSourcePackage) -> frozenset[str]:
    names = {_METADATA}
    for index, dataset in enumerate(package.datasets):
        data, schema, pages = _names(index, _manifest(dataset))
        names.update((data, schema, *pages))
    _require(len(names) <= SAVED_ODOO_PACKAGE_MAX_MEMBERS)
    return frozenset(names)


def _metadata(retained: RetainedCompanyCapture) -> bytes:
    projection = retained.projection
    package = projection.package
    if package is None:
        raise MigrationFoundationError("Exact accepted company package is unavailable")
    return canonical_json(
        {
            "format_version": ARCHIVE_METADATA_VERSION,
            "capture_kind": SAVED_ODOO_COMPANY_SET_KIND,
            "definition": asdict(retained.definition),
            "definition_hash": retained.definition.content_hash,
            "version": asdict(retained.version),
            "version_hash": retained.version.content_hash,
            "data_version": asdict(projection.data_version),
            "package": _package_payload(package),
            "scope": json.loads(projection.models[0].scope.to_protected_json()),
        }
    ).encode("utf-8")


class OdooSavedCompanyArchiveBackend:
    """Read exact authorized group roots and reuse the same encrypted codec."""

    def __init__(
        self,
        artifacts: DataVersionSourceArtifactStore,
        observations: ProtectedOdooCompanyCaptureStore,
    ) -> None:
        self.artifacts = artifacts
        self.observations = observations

    def export(
        self,
        retained: RetainedCompanyCapture,
        *,
        destination: Path,
        password: str,
        cancellation: CancellationProbe | None,
    ) -> Path:
        """Archive only the already authenticated capture; never serialize credentials."""
        package = retained.projection.package
        if package is None:
            raise MigrationFoundationError(
                "Exact accepted company package is unavailable"
            )
        require_retained_company_projection(
            retained.definition, retained.version, retained.projection
        )
        required_names = _member_names(package)
        encoded = _metadata(retained)
        _require(len(encoded) <= MAX_ARCHIVE_METADATA_BYTES)
        # Reject over-limit complete archives before staging any protected
        # plaintext. Protected-size accounting includes small encryption
        # overhead and is deliberately conservative here.
        total_bytes = len(encoded)
        for dataset in package.datasets:
            snapshot_bytes = self.artifacts.source_snapshot_size(
                package.data_version_id,
                dataset.snapshot_storage_key,
            )
            if snapshot_bytes > SAVED_ODOO_PACKAGE_MAX_MEMBER_BYTES:
                raise WorkspaceError(
                    "A saved company archive model exceeds its package size limit"
                )
            total_bytes += snapshot_bytes + _manifest(dataset).protected_size_bytes
        if total_bytes > SAVED_ODOO_PACKAGE_MAX_TOTAL_BYTES:
            raise WorkspaceError(
                "Saved company evidence exceeds the package size limit"
            )
        with (
            tempfile.TemporaryDirectory(prefix="impodo-group-archive-") as directory,
            ExitStack() as stack,
        ):
            root = Path(directory)
            members: dict[str, Path | bytes] = {_METADATA: encoded}
            expected_hashes = {_METADATA: "sha256:" + sha256(encoded).hexdigest()}
            for index, dataset in enumerate(package.datasets):
                require_not_cancelled(cancellation)
                manifest = _manifest(dataset)
                data, schema, pages = _names(index, manifest)
                expected_hashes[data] = manifest.snapshot_artifact_hash
                members[data] = stack.enter_context(
                    self.artifacts.materialize_source_snapshot(
                        package.data_version_id,
                        dataset.snapshot_storage_key,
                        expected_sha256=manifest.snapshot_artifact_hash,
                    )
                )
                schema_path = root / f"schema-{index}.json"
                schema_bytes = self.observations.read_schema_bytes(manifest)
                expected_hashes[schema] = "sha256:" + sha256(schema_bytes).hexdigest()
                schema_path.write_bytes(schema_bytes)
                schema_path.chmod(0o600)
                members[schema] = schema_path
                for page_index, page in enumerate(pages):
                    require_not_cancelled(cancellation)
                    path = root / f"page-{index}-{page_index}.parquet"
                    page_bytes = self.observations.read_page_bytes(manifest, page_index)
                    expected_hashes[page] = "sha256:" + sha256(page_bytes).hexdigest()
                    path.write_bytes(page_bytes)
                    path.chmod(0o600)
                    members[page] = path
            _require(set(members) == required_names)
            require_not_cancelled(cancellation)
            write_saved_odoo_package(
                destination,
                members,
                password=password,
                expected_member_hashes=expected_hashes,
            )
        return Path(destination)

    def verify(
        self,
        path: Path,
        *,
        password: str,
        cancellation: CancellationProbe | None,
    ) -> VerifiedCompanyArchive:
        """Authenticate encrypted transport and complete original typed evidence offline."""
        with open_verified_company_archive(
            path, password=password, cancellation=cancellation
        ) as (_, receipt):
            return receipt


@contextmanager
def open_verified_company_archive(
    path: Path,
    *,
    password: str,
    cancellation: CancellationProbe | None,
) -> Iterator[tuple[SavedOdooPackageContents, VerifiedCompanyArchive]]:
    """Retain verified temporary members only for one bounded archive operation."""
    require_not_cancelled(cancellation)
    with tempfile.TemporaryDirectory(prefix="impodo-group-verify-") as directory:
        contents = read_saved_odoo_package(
            path, Path(directory) / "verified", password=password
        )
        receipt = verify_company_archive_contents(contents, cancellation)
        yield contents, receipt


def verify_company_archive_contents(
    contents: SavedOdooPackageContents,
    cancellation: CancellationProbe | None,
) -> VerifiedCompanyArchive:
    """Share the exact semantic verifier across transport and re-owned members."""
    verified, _ = _verified_projection(contents, cancellation)
    return verified


def project_retained_archive_contents(
    contents: SavedOdooPackageContents,
    retained: RetainedCompanyArchiveImport,
    *,
    consume_logical: Callable[[CompanyLogicalRecord], None] | None = None,
    consume_context: Callable[[CompanyContextRecord, int], None] | None = None,
    cancellation: CancellationProbe | None = None,
) -> ArchivedCompanySourceProjection:
    """Deliver the common typed rows with independent receiving evidence only.

    The caller must already have admitted the retained receiving owner and
    recheck that exact record after the scan. Callbacks remain provisional.
    """
    verified, historical = _verified_projection(
        contents,
        cancellation,
        consume_logical=consume_logical,
        consume_context=consume_context,
    )
    return _receiving_archive_projection(verified, historical, retained)


def retained_archive_source_material(
    contents: SavedOdooPackageContents,
    retained: RetainedCompanyArchiveImport,
    *,
    cancellation: CancellationProbe | None = None,
) -> RetainedCompanyArchiveMaterial:
    """Verify the complete original archive and expose bounded authenticated models."""
    verified, historical = _verified_projection(contents, cancellation)
    projection = _receiving_archive_projection(verified, historical, retained)
    package = historical.package
    if package is None:
        raise MigrationFoundationError("Historical archive source package is unavailable")
    scope = historical.models[0].scope
    evidence = _ArchiveEvidence(contents, package)
    verifier = CompanyCaptureEvidenceVerifier(evidence, evidence)
    return RetainedCompanyArchiveMaterial(
        retained, projection,
        verifier.iter_verified_archive_models(package, scope, cancellation=cancellation),
    )


def _receiving_archive_projection(
    verified: VerifiedCompanyArchive,
    historical: CompanySourceProjection,
    retained: RetainedCompanyArchiveImport,
) -> ArchivedCompanySourceProjection:
    _require(verified == retained.verified)
    return ArchivedCompanySourceProjection(
        ArchivedCompanySourceProjectionReceipt(
            retained.project_id,
            retained.import_id,
            retained.content_hash,
            verified.package_hash,
            verified.source_version_hash,
            historical.receipt.content_hash,
            historical.receipt.models,
        ),
        historical.models,
        historical.verified_models,
    )


def _verified_projection(
    contents: SavedOdooPackageContents,
    cancellation: CancellationProbe | None,
    *,
    consume_logical: Callable[[CompanyLogicalRecord], None] | None = None,
    consume_context: Callable[[CompanyContextRecord, int], None] | None = None,
) -> tuple[VerifiedCompanyArchive, CompanySourceProjection]:
    """Internal historical projection, never returned as receiving authority."""
    try:
        return _verify(
            contents,
            cancellation,
            consume_logical=_guard_archive_consumer(consume_logical),
            consume_context=_guard_archive_consumer(consume_context),
        )
    except _ArchiveProjectionConsumerFailure as error:
        raise error.error from None
    except (
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        OSError,
        RecursionError,
    ) as error:
        raise WorkspaceError(
            "The saved multi-company archive evidence is invalid or incomplete"
        ) from error


class _ArchiveProjectionConsumerFailure(RuntimeError):
    """Preserve a provisional consumer's failure, not an archive-corruption error."""

    def __init__(self, error: Exception) -> None:
        super().__init__("Company archive projection consumer failed")
        self.error = error


def _guard_archive_consumer[**P](
    callback: Callable[P, None] | None,
) -> Callable[P, None] | None:
    if callback is None:
        return None

    def guarded(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            callback(*args, **kwargs)
        except Exception as error:
            raise _ArchiveProjectionConsumerFailure(error) from error

    return guarded


class _ArchiveEvidence:
    """An isolated immutable reader: archive paths cannot address project storage."""

    def __init__(
        self, contents: SavedOdooPackageContents, package: DataVersionSourcePackage
    ) -> None:
        self._contents = contents
        self._data_version_id = package.data_version_id
        self._members = {member.name: member for member in contents.manifest.members}
        self._paths = dict(contents.member_paths)
        self._datasets = {
            dataset.snapshot_storage_key: _names(index, _manifest(dataset))[0]
            for index, dataset in enumerate(package.datasets)
        }
        self._manifests = {
            dataset.dataset_id: _names(index, _manifest(dataset))
            for index, dataset in enumerate(package.datasets)
        }
        _require(len(self._datasets) == len(package.datasets))
        _require(set(self._members) == _member_names(package))

    def _snapshot(self, data_version_id: str, storage_key: str) -> str:
        _require(data_version_id == self._data_version_id)
        return self._datasets[storage_key]

    def source_snapshot_size(self, data_version_id: str, storage_key: str) -> int:
        return self._members[self._snapshot(data_version_id, storage_key)].size_bytes

    @contextmanager
    def materialize_source_snapshot(
        self, data_version_id: str, storage_key: str, *, expected_sha256: str
    ) -> Iterator[Path]:
        name = self._snapshot(data_version_id, storage_key)
        _require(self._members[name].sha256 == expected_sha256)
        yield self._paths[name]

    def _read_protected(self, name: str) -> bytes:
        _require(self._members[name].size_bytes <= MAX_PROJECT_EVIDENCE_BYTES)
        return self._paths[name].read_bytes()

    def read_schema(
        self, manifest: OdooCompanyCaptureManifest
    ) -> CompanyCaptureModelSchema:
        _, schema, _ = self._manifests[manifest.dataset_id]
        return decode_company_schema(manifest, self._read_protected(schema))

    def read(
        self, manifest: OdooCompanyCaptureManifest
    ) -> Iterator[CompanyCaptureFact]:
        _, _, pages = self._manifests[manifest.dataset_id]
        for index, name in enumerate(pages):
            yield from decode_company_page(manifest, index, self._read_protected(name))


def _verify(
    contents: SavedOdooPackageContents,
    cancellation: CancellationProbe | None,
    *,
    consume_logical: Callable[[CompanyLogicalRecord], None] | None = None,
    consume_context: Callable[[CompanyContextRecord, int], None] | None = None,
) -> tuple[VerifiedCompanyArchive, CompanySourceProjection]:
    metadata = contents.path(_METADATA)
    _require(metadata.stat().st_size <= MAX_ARCHIVE_METADATA_BYTES)
    raw = metadata.read_bytes()
    payload = json.loads(raw)
    _require(canonical_json(payload).encode() == raw)
    _require(
        isinstance(payload, dict)
        and set(payload)
        == {
            "format_version",
            "capture_kind",
            "definition",
            "definition_hash",
            "version",
            "version_hash",
            "data_version",
            "package",
            "scope",
        }
    )
    _require(
        type(payload["format_version"]) is int
        and payload["format_version"] == ARCHIVE_METADATA_VERSION
        and payload["capture_kind"] == SAVED_ODOO_COMPANY_SET_KIND
    )
    definition = SavedOdooDataDefinition(
        **{
            **payload["definition"],
            **{
                key: datetime.fromisoformat(payload["definition"][key])
                for key in ("created_at", "updated_at")
            },
        }
    )
    version = SavedOdooCompanyDataVersion(
        **{
            **payload["version"],
            "captured_at": datetime.fromisoformat(payload["version"]["captured_at"]),
            **{
                key: tuple(tuple(item) for item in payload["version"][key])
                for key in ("manifest_hashes", "row_counts")
            },
        }
    )
    data = DataVersion(
        **{
            **payload["data_version"],
            **{
                key: datetime.fromisoformat(payload["data_version"][key])
                for key in ("created_at", "updated_at", "frozen_at")
            },
        }
    )
    package = _decode_package(payload["package"])
    scope = OdooSourceCompanyScope.from_protected_json(canonical_json(payload["scope"]))
    acceptance = package.company_acceptance
    if acceptance is None or package.state is not SourcePackageState.FROZEN:
        raise MigrationFoundationError(
            "Saved company archive source acceptance is unavailable"
        )
    _require(
        definition.content_hash == payload["definition_hash"]
        and version.content_hash == payload["version_hash"]
        and definition.latest_version is not None
        and version.version_number <= definition.latest_version
        and canonical_json(asdict(definition)) == canonical_json(payload["definition"])
        and canonical_json(asdict(version)) == canonical_json(payload["version"])
        and canonical_json(asdict(data)) == canonical_json(payload["data_version"])
        and data.data_version_id == package.data_version_id
        and data.project_id == package.project_id
        and data.frozen_at == package.frozen_at
    )
    evidence = _ArchiveEvidence(contents, package)
    projected = project_company_capture_rows(
        package,
        scope,
        CompanyCaptureEvidenceVerifier(evidence, evidence),
        consume_logical=consume_logical,
        consume_context=consume_context,
        cancellation=cancellation,
    )
    projection = CompanySourceProjection(
        CompanySourceProjectionReceipt(acceptance, projected.summaries),
        data,
        projected.models,
        projected.verified_models,
        package,
    )
    require_retained_company_projection(definition, version, projection)
    _require(_metadata(RetainedCompanyCapture(definition, version, projection)) == raw)
    require_not_cancelled(cancellation)
    verified = VerifiedCompanyArchive(
        content_hash(contents.manifest.to_dict()),
        version.content_hash,
        version.version_number,
        definition.odoo_major,
        SavedOdooCompanyConfiguration.from_definition(definition).company_count,
        version.row_counts,
    )
    return verified, projection
