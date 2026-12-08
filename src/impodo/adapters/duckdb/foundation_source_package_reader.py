"""Read hash-verified Data version source-package state."""

from __future__ import annotations

import json
from datetime import datetime

from impodo.application.data_version.company_acceptance_receipt import (
    CompanyArchiveSourceAcceptanceReceipt,
    CompanyCaptureAcceptanceReceipt,
    CompanySourceAcceptanceReceipt,
    decode_company_capture_acceptance,
)
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    SourcePackageCatalog,
    SourcePackageConfiguration,
    SourcePackageDataset,
    SourcePackageFile,
    SourcePackageOrigin,
    SourcePackageState,
)
from impodo.application.shared.performance import performance_count, performance_phase
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScopeReference
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.workspace.contracts import SourceDatasetColumn

from ...domain.source_binding import source_binding_from_dict


class FoundationSourcePackageReader:
    """Own stored source-package reconstruction and content-hash checks."""

    def __init__(self, repository) -> None:
        self._repository = repository

    def get(self, data_version_id: str) -> DataVersionSourcePackage | None:
        """Measure one complete verified read without retaining source values."""
        with performance_phase("source_package"):
            performance_count("source_package_reads")
            return self._get(data_version_id)

    def _get(self, data_version_id: str) -> DataVersionSourcePackage | None:
        data_version = self._repository._get_data_version_registry(data_version_id)
        path = self._repository.database.ensure_data_version_store(data_version)
        with self._repository.database.connect(path) as connection:
            connection.begin()
            try:
                return read_source_package_store(
                    connection,
                    expected_data_version_id=data_version.data_version_id,
                    expected_project_id=data_version.project_id,
                )
            finally:
                connection.rollback()


def read_source_package_store(
    connection,
    *,
    expected_data_version_id: str,
    expected_project_id: str,
) -> DataVersionSourcePackage | None:
    """Rebuild and verify one immutable package without opening the registry.

    Background workspace workers already receive their exact Project and
    DataVersion identities from the browser process. Keeping this reader at
    the DataVersion-store boundary lets those workers validate and consume the
    frozen package without contending for the shared registry database.
    """

    identity = connection.execute(
        """
        SELECT data_version_id, project_id, source_package_hash, state
          FROM data_version_identity
         WHERE singleton_id = 1
        """
    ).fetchone()
    if identity is None or identity[:2] != (
        expected_data_version_id,
        expected_project_id,
    ):
        raise MigrationConflictError(
            "Stored source package belongs to another DataVersion"
        )
    state = connection.execute(
        """
        SELECT revision, state, origin, package_hash, updated_at, frozen_at,
               odoo_company_scope_json
          FROM source_package_state WHERE singleton_id = 1
        """
    ).fetchone()
    if state is None or int(state[0]) == 0:
        return None
    files = tuple(
        SourcePackageFile(
            file_id=str(row[0]),
            display_name=str(row[1]),
            storage_key=str(row[2]),
            size_bytes=int(row[3]),
            sha256=str(row[4]),
            received_at=datetime.fromisoformat(str(row[5])),
        )
        for row in connection.execute(
            "SELECT * FROM source_package_file ORDER BY file_id"
        ).fetchall()
    )
    catalog_rows = connection.execute(
        "SELECT * FROM source_package_catalog ORDER BY file_id"
    ).fetchall()
    catalogs = tuple(
        SourcePackageCatalog(
            file_id=str(row[0]),
            source_sha256=str(row[1]),
            payload=_json_mapping(str(row[3])),
        )
        for row in catalog_rows
    )
    if any(
        item.content_hash != str(row[2])
        for item, row in zip(catalogs, catalog_rows, strict=True)
    ):
        raise MigrationConflictError(
            "Stored source catalogue hash is inconsistent"
        )
    configuration_rows = connection.execute(
        "SELECT * FROM source_package_configuration ORDER BY file_id"
    ).fetchall()
    configurations = tuple(
        SourcePackageConfiguration(
            file_id=str(row[0]),
            catalog_hash=str(row[1]),
            payload=_json_mapping(str(row[3])),
        )
        for row in configuration_rows
    )
    if any(
        item.content_hash != str(row[2])
        for item, row in zip(
            configurations,
            configuration_rows,
            strict=True,
        )
    ):
        raise MigrationConflictError("Stored source confirmation hash is inconsistent")
    datasets = tuple(
        SourcePackageDataset(
            dataset_id=str(row[0]),
            display_name=str(row[1]),
            source_file_ids=tuple(json.loads(str(row[2]))),
            source=source_binding_from_dict(_json_mapping(str(row[3]))),
            row_count=int(row[4]),
            columns=_source_columns(str(row[5])),
            schema_hash=str(row[6]),
            snapshot_hash=str(row[7]),
            snapshot_storage_key=str(row[8]),
            manifest=_json_mapping(str(row[9])),
        )
        for row in connection.execute(
            "SELECT * FROM source_package_dataset ORDER BY dataset_id"
        ).fetchall()
    )
    try:
        company_scope = (
            OdooSourceCompanyScopeReference.from_json(str(state[6]))
            if state[6] is not None
            else None
        )
    except (ValueError, TypeError) as error:
        raise MigrationConflictError(
            "Stored source company choice is invalid"
        ) from error
    state_value = SourcePackageState(str(state[1]))
    acceptance = (
        read_company_acceptance_receipt(
            connection,
            revision=int(state[0]),
            package_hash=str(state[3]),
            frozen_at=str(state[5]),
        )
        if company_scope is not None and state_value is SourcePackageState.FROZEN
        else None
    )
    package = DataVersionSourcePackage(
        data_version_id=expected_data_version_id,
        project_id=expected_project_id,
        revision=int(state[0]),
        origin=SourcePackageOrigin(str(state[2])),
        state=state_value,
        files=files,
        catalogs=catalogs,
        configurations=configurations,
        datasets=datasets,
        odoo_company_scope=company_scope,
        company_acceptance=acceptance if isinstance(acceptance, CompanySourceAcceptanceReceipt) else None,
        company_archive_acceptance=acceptance if isinstance(acceptance, CompanyArchiveSourceAcceptanceReceipt) else None,
        updated_at=datetime.fromisoformat(str(state[4])),
        frozen_at=(
            datetime.fromisoformat(str(state[5])) if state[5] is not None else None
        ),
    )
    computed_hash = package.content_hash
    if computed_hash != str(state[3]) or (
        identity[2] is not None and computed_hash != str(identity[2])
    ):
        raise MigrationConflictError("Stored source package hash is inconsistent")
    if company_scope is not None and (
        identity[3] != state_value.value
        or identity[2] != (computed_hash if state_value is SourcePackageState.FROZEN else None)
    ):
        raise MigrationConflictError("Stored company source acceptance identity is inconsistent")
    return package


def read_company_acceptance_receipt(
    connection,
    *,
    revision: int,
    package_hash: str,
    frozen_at: str,
) -> CompanyCaptureAcceptanceReceipt:
    """Reopen exactly one immutable source-store freeze event and its receipt."""
    rows = connection.execute(
        """SELECT detail_json, occurred_at FROM source_package_event
             WHERE revision = ? AND event_type = 'SOURCE_PACKAGE_FROZEN'
             LIMIT 2""",
        [revision],
    ).fetchall()
    if len(rows) != 1 or str(rows[0][1]) != frozen_at:
        raise MigrationConflictError(
            "Frozen company source has no unique acceptance event"
        )
    try:
        detail = _json_mapping(str(rows[0][0]))
        receipt = decode_company_capture_acceptance(detail.get("company_acceptance"))
        if (
            detail
            != {
                "package_hash": package_hash,
                "company_acceptance": receipt.to_dict(),
                "request_hash": receipt.request_hash,
            }
            or receipt.package_hash != package_hash
            or receipt.package_revision + 1 != revision
        ):
            raise MigrationConflictError("Stored company acceptance receipt is inconsistent")
        return receipt
    except (TypeError, ValueError) as error:
        raise MigrationConflictError("Stored company acceptance receipt is invalid") from error


def _json_mapping(value: str) -> dict[str, object]:
    payload = json.loads(value)
    if not isinstance(payload, dict):
        raise MigrationConflictError("Stored source package payload is invalid")
    return payload


def _source_columns(value: str) -> tuple[SourceDatasetColumn, ...]:
    payload = json.loads(value)
    if not isinstance(payload, list) or any(
        not isinstance(item, dict) for item in payload
    ):
        raise MigrationConflictError("Stored source dataset columns are invalid")
    try:
        return tuple(
            SourceDatasetColumn(
                ordinal=int(item["ordinal"]),
                source_name=str(item["source_name"]),
                stable_key=str(item["stable_key"]),
                candidate_type=str(item["candidate_type"]),
            )
            for item in payload
        )
    except (KeyError, TypeError, ValueError) as error:
        raise MigrationConflictError(
            "Stored source dataset columns are invalid"
        ) from error
