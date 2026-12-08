"""Store company observation pages as authenticated, typed Parquet bytes."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import ExitStack
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from uuid import UUID, uuid5

import polars as pl

from impodo.domain.odoo.company_capture_manifest import (
    CompanyCaptureFact,
    CompanyCapturePageReference,
    CompanyCaptureSchemaReference,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.source_snapshot import EncodedSourceCell

from .protected_project_evidence_store import (
    MAX_PROJECT_EVIDENCE_BYTES,
    ProtectedProjectEvidenceStore,
)

_KIND = "odoo-company-observations"
_SCHEMA_KIND = "odoo-company-capture-schemas"
_BASE = ("row_ordinal", "record_id", "company_id", "write_date")


def _schema(
    scoped_fields: tuple[str, ...], relationships: tuple[str, ...]
) -> dict[str, pl.DataType | type[pl.DataType]]:
    return {
        "row_ordinal": pl.Int64,
        "record_id": pl.Int64,
        "company_id": pl.Int64,
        "write_date": pl.String,
        **{f"v_{index}": pl.String for index, _ in enumerate(scoped_fields)},
        **{f"k_{index}": pl.UInt8 for index, _ in enumerate(scoped_fields)},
        **{f"r_{index}": pl.List(pl.Int64) for index, _ in enumerate(relationships)},
    }


def _physical_row(
    fact: CompanyCaptureFact, fields: tuple[str, ...], relationships: tuple[str, ...]
) -> tuple[object, ...]:
    values = dict(fact.values)
    links = dict(fact.relationships)
    if set(values) != (set(fields) if fact.company_id is not None else set()) or set(
        links
    ) != set(relationships):
        raise MigrationFoundationError("Company observation projection changed")
    encoded = (
        tuple(EncodedSourceCell.from_python(values[field]) for field in fields)
        if fact.company_id is not None
        else ()
    )
    return (
        fact.row_ordinal,
        fact.record_id,
        fact.company_id,
        str(fact.write_date) if fact.write_date is not None else None,
        *((cell.text for cell in encoded) if encoded else (None,) * len(fields)),
        *((int(cell.kind) for cell in encoded) if encoded else (None,) * len(fields)),
        *(list(links[field]) for field in relationships),
    )


def _restore_row(
    row: tuple, fields: tuple[str, ...], relationships: tuple[str, ...]
) -> CompanyCaptureFact:
    number, record_id, company_id, write_date = row[: len(_BASE)]
    offset = len(_BASE)
    texts = row[offset : offset + len(fields)]
    kinds = row[offset + len(fields) : offset + 2 * len(fields)]
    links = row[offset + 2 * len(fields) :]
    if company_id is None:
        if any(value is not None for value in (*texts, *kinds)):
            raise MigrationFoundationError(
                "Broad company fact has unexpected scoped values"
            )
        values = ()
    else:
        values = tuple(
            (
                name,
                EncodedSourceCell.from_portable_dict(
                    {"text": value, "kind": kind}
                ).to_python(),
            )
            for name, value, kind in zip(fields, texts, kinds, strict=True)
        )
    return CompanyCaptureFact(
        number,
        record_id,
        company_id,
        datetime.fromisoformat(write_date) if write_date is not None else None,
        values,
        tuple(
            (name, tuple(ids)) for name, ids in zip(relationships, links, strict=True)
        ),
    )


def _page_hash(plan_hash: str, snapshot_hash: str, index: int, raw: bytes) -> str:
    return content_hash(
        {
            "plan": plan_hash,
            "snapshot": snapshot_hash,
            "page": index,
            "parquet_sha256": "sha256:" + sha256(raw).hexdigest(),
        }
    )


def _artifact_id(publication_id: str, plan_hash: str, index: int) -> str:
    return str(uuid5(UUID(publication_id), f"{plan_hash}:{index}"))


def _schema_artifact_id(publication_id: str, plan_hash: str) -> str:
    return str(uuid5(UUID(publication_id), f"{plan_hash}:schema"))


def _schema_hash(plan_hash: str, snapshot_hash: str, raw: bytes) -> str:
    return content_hash(
        {
            "plan": plan_hash,
            "snapshot": snapshot_hash,
            "schema_sha256": "sha256:" + sha256(raw).hexdigest(),
        }
    )


def _encode_pages(
    facts: Iterable[CompanyCaptureFact],
    fields: tuple[str, ...],
    relationships: tuple[str, ...],
    *,
    batch_rows: int,
) -> Iterator[tuple[int, bytes]]:
    schema = _schema(fields, relationships)

    def encode(batch: list[tuple[object, ...]]) -> Iterator[tuple[int, bytes]]:
        frame = pl.DataFrame(
            batch,
            schema=schema,
            orient="row",
        )
        stream = BytesIO()
        frame.write_parquet(stream, compression="zstd")
        raw = stream.getvalue()
        if len(raw) > MAX_PROJECT_EVIDENCE_BYTES:
            if len(batch) < 2:
                raise MigrationFoundationError(
                    "The company observation exceeds its protected page limit"
                )
            midpoint = len(batch) // 2
            del frame, stream, raw
            yield from encode(batch[:midpoint])
            yield from encode(batch[midpoint:])
        else:
            yield len(batch), raw

    batch: list[tuple[object, ...]] = []
    byte_count = 0
    for fact in facts:
        row = _physical_row(fact, fields, relationships)
        size = sum(
            len(value.encode("utf-8"))
            if isinstance(value, str)
            else 8 * len(value)
            if isinstance(value, list)
            else 8
            for value in row
        )
        # Bound the in-memory physical page before compression. The source
        # policy already bounds any individual scalar and row.
        if batch and (
            len(batch) >= batch_rows
            or byte_count + size > MAX_PROJECT_EVIDENCE_BYTES // 2
        ):
            yield from encode(batch)
            batch = []
            byte_count = 0
        batch.append(row)
        byte_count += size
    if batch:
        yield from encode(batch)


class ProtectedOdooCompanyCaptureStore:
    """Use existing Project encryption and authenticate each bounded page on read."""

    def __init__(self, evidence: ProtectedProjectEvidenceStore) -> None:
        self._evidence = evidence

    def put_schema(
        self,
        project_id: str,
        publication_id: str,
        plan_hash: str,
        snapshot_hash: str,
        schema: CompanyCaptureModelSchema,
        *,
        maximum_bytes: int,
    ) -> CompanyCaptureSchemaReference:
        """Retain exact reviewed metadata inside one authenticated budgeted artifact."""
        raw = schema.to_protected_json().encode("utf-8")
        if len(raw) > MAX_PROJECT_EVIDENCE_BYTES or len(raw) + 36 > maximum_bytes:
            raise MigrationFoundationError(
                "Company schema exceeds the capture byte limit"
            )
        logical_hash = _schema_hash(plan_hash, snapshot_hash, raw)
        stored = self._evidence.put_artifact(
            project_id,
            artifact_kind=_SCHEMA_KIND,
            artifact_id=_schema_artifact_id(publication_id, plan_hash),
            logical_hash=logical_hash,
            payload=raw,
        )
        return CompanyCaptureSchemaReference(
            logical_hash, stored.artifact_hash, stored.size_bytes
        )

    def read_schema(
        self, manifest: OdooCompanyCaptureManifest
    ) -> CompanyCaptureModelSchema:
        """Authenticate exact metadata against the publication and shared snapshot."""
        return _decode_schema(manifest, self.read_schema_bytes(manifest))

    def read_schema_bytes(self, manifest: OdooCompanyCaptureManifest) -> bytes:
        """Read the exact protected bytes for authorized encrypted archive export."""
        reference = manifest.schema
        try:
            raw = self._evidence.read(
                manifest.project_id,
                storage_key=self._evidence.artifact_storage_key(
                    manifest.project_id,
                    artifact_kind=_SCHEMA_KIND,
                    artifact_id=_schema_artifact_id(
                        manifest.publication_id, manifest.plan_hash
                    ),
                    logical_hash=reference.logical_hash,
                ),
                logical_hash=reference.logical_hash,
                expected_artifact_hash=reference.artifact_hash,
            )
            _require_schema_bytes(manifest, raw)
            return raw
        except (ValueError, TypeError, OSError, RuntimeError) as error:
            raise MigrationFoundationError(
                "Company schema evidence is unavailable or changed"
            ) from error

    def discard_schema(
        self,
        project_id: str,
        publication_id: str,
        plan_hash: str,
        reference: CompanyCaptureSchemaReference,
    ) -> None:
        """Compensate only the authenticated unpublished schema artifact."""
        self._evidence.discard_unpublished_artifact(
            project_id,
            artifact_kind=_SCHEMA_KIND,
            artifact_id=_schema_artifact_id(publication_id, plan_hash),
            logical_hash=reference.logical_hash,
            expected_artifact_hash=reference.artifact_hash,
        )

    def put(
        self,
        project_id: str,
        publication_id: str,
        plan_hash: str,
        snapshot_hash: str,
        facts: Iterable[CompanyCaptureFact],
        *,
        scoped_fields: tuple[str, ...],
        relationship_fields: tuple[str, ...],
        batch_rows: int,
        maximum_bytes: int,
    ) -> tuple[CompanyCapturePageReference, ...]:
        """Publish protected observations without any clear-text temporary file."""
        with ExitStack() as cleanup:
            references: list[CompanyCapturePageReference] = []
            total = 0
            for index, (count, raw) in enumerate(
                _encode_pages(
                    facts, scoped_fields, relationship_fields, batch_rows=batch_rows
                )
            ):
                logical_hash = _page_hash(plan_hash, snapshot_hash, index, raw)
                # The Project store authenticates fixed overhead as well as payload.
                total += len(raw) + 36
                if total > maximum_bytes:
                    raise MigrationFoundationError(
                        "Company observations exceed the capture byte limit"
                    )
                stored = self._evidence.put_artifact(
                    project_id,
                    artifact_kind=_KIND,
                    artifact_id=_artifact_id(publication_id, plan_hash, index),
                    logical_hash=logical_hash,
                    payload=raw,
                )
                reference = CompanyCapturePageReference(
                    logical_hash, stored.artifact_hash, count, stored.size_bytes
                )
                references.append(reference)
                cleanup.callback(
                    self._discard_page,
                    project_id,
                    publication_id,
                    plan_hash,
                    index,
                    reference,
                )
            cleanup.pop_all()
            return tuple(references)

    def inventory_bytes(self, project_id: str) -> int:
        """Count retained company evidence, including interrupted attempts."""
        return self._evidence.inventory_bytes(
            project_id, artifact_kind=_KIND
        ) + self._evidence.inventory_bytes(project_id, artifact_kind=_SCHEMA_KIND)

    def discard(
        self,
        project_id: str,
        publication_id: str,
        plan_hash: str,
        references: tuple[CompanyCapturePageReference, ...],
    ) -> None:
        """Compensate pages of exactly one unpublished capture attempt."""
        for index, reference in enumerate(references):
            self._discard_page(project_id, publication_id, plan_hash, index, reference)

    def _discard_page(
        self,
        project_id: str,
        publication_id: str,
        plan_hash: str,
        index: int,
        reference: CompanyCapturePageReference,
    ) -> None:
        self._evidence.discard_unpublished_artifact(
            project_id,
            artifact_kind=_KIND,
            artifact_id=_artifact_id(publication_id, plan_hash, index),
            logical_hash=reference.logical_hash,
            expected_artifact_hash=reference.artifact_hash,
        )

    def read_page_bytes(
        self, manifest: OdooCompanyCaptureManifest, index: int
    ) -> bytes:
        """Authenticate one exact page without exposing project encryption keys."""
        try:
            reference = manifest.pages[index]
            raw = self._evidence.read(
                manifest.project_id,
                storage_key=self._evidence.artifact_storage_key(
                    manifest.project_id,
                    artifact_kind=_KIND,
                    artifact_id=_artifact_id(
                        manifest.publication_id, manifest.plan_hash, index
                    ),
                    logical_hash=reference.logical_hash,
                ),
                logical_hash=reference.logical_hash,
                expected_artifact_hash=reference.artifact_hash,
            )
            _require_page_bytes(manifest, index, raw)
            return raw
        except (ValueError, TypeError, OSError, RuntimeError, IndexError) as error:
            raise MigrationFoundationError(
                "Company observation evidence is unavailable or changed"
            ) from error

    def read(
        self, manifest: OdooCompanyCaptureManifest
    ) -> Iterator[CompanyCaptureFact]:
        """Authenticate and decode pages in their exact protected row order."""
        for index in range(len(manifest.pages)):
            yield from _decode_page(
                manifest, index, self.read_page_bytes(manifest, index)
            )


def _require_schema_bytes(manifest: OdooCompanyCaptureManifest, raw: bytes) -> None:
    reference = manifest.schema
    if (
        len(raw) + 36 != reference.size_bytes
        or len(raw) > MAX_PROJECT_EVIDENCE_BYTES
        or _schema_hash(manifest.plan_hash, manifest.snapshot_hash, raw)
        != reference.logical_hash
    ):
        raise MigrationFoundationError("Company schema bytes differ")


def decode_company_schema(
    manifest: OdooCompanyCaptureManifest, raw: bytes
) -> CompanyCaptureModelSchema:
    """Validate original plaintext schema identity before decoding an offline member."""
    _require_schema_bytes(manifest, raw)
    return _decode_schema(manifest, raw)


def _decode_schema(
    manifest: OdooCompanyCaptureManifest, raw: bytes
) -> CompanyCaptureModelSchema:
    try:
        schema = CompanyCaptureModelSchema.from_protected_json(raw.decode("utf-8"))
        if schema.model != manifest.model or schema.odoo_major != manifest.odoo_major:
            raise ValueError("Schema model or version differs")
        return schema
    except (ValueError, TypeError, OSError, RuntimeError) as error:
        raise MigrationFoundationError(
            "Company schema evidence is unavailable or changed"
        ) from error


def _require_page_bytes(
    manifest: OdooCompanyCaptureManifest, index: int, raw: bytes
) -> None:
    reference = manifest.pages[index]
    if (
        len(raw) + 36 != reference.size_bytes
        or len(raw) > MAX_PROJECT_EVIDENCE_BYTES
        or _page_hash(manifest.plan_hash, manifest.snapshot_hash, index, raw)
        != reference.logical_hash
    ):
        raise MigrationFoundationError("Company observation bytes differ")


def _decode_page(
    manifest: OdooCompanyCaptureManifest, index: int, raw: bytes
) -> Iterator[CompanyCaptureFact]:
    try:
        frame = pl.read_parquet(BytesIO(raw))
        if (
            dict(frame.schema)
            != _schema(manifest.scoped_fields, manifest.relationship_fields)
            or frame.height != manifest.pages[index].row_count
        ):
            raise ValueError("Observation page contract differs")
        for row in frame.iter_rows(named=False):
            yield _restore_row(
                row, manifest.scoped_fields, manifest.relationship_fields
            )
    except (
        ValueError,
        TypeError,
        OSError,
        RuntimeError,
        pl.exceptions.PolarsError,
    ) as error:
        raise MigrationFoundationError(
            "Company observation evidence is unavailable or changed"
        ) from error


def decode_company_page(
    manifest: OdooCompanyCaptureManifest, index: int, raw: bytes
) -> Iterator[CompanyCaptureFact]:
    """Validate original plaintext page bytes and decode exact ordered facts."""
    _require_page_bytes(manifest, index, raw)
    yield from _decode_page(manifest, index, raw)
