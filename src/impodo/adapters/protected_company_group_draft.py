"""Authenticate bounded protected group draft pages under existing Project encryption."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from hashlib import sha256
from uuid import UUID, uuid4, uuid5

from impodo.application.data_version.company_group_direct_create import (
    prepared_direct_create_count,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftArtifactReference,
    CompanyGroupDraftManifest,
    CompanyGroupDraftPageReference,
    CompanyGroupDraftRequest,
    CompanyGroupDraftRevision,
    CompanyGroupDraftStagedEvidence,
)
from impodo.application.shared.secrets import SecretStoreError
from impodo.domain.cutover.models import MigrationCutoverError
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import (
    CanonicalJsonObjectHasher,
    canonical_json,
    content_hash,
)

from .protected_project_evidence_store import (
    MAX_PROJECT_EVIDENCE_BYTES,
    ProtectedProjectEvidenceStore,
)

_KIND = "odoo-company-group-drafts"
_PAGE_BYTES = MAX_PROJECT_EVIDENCE_BYTES // 2
_ROW_KEYS = frozenset(
    {
        "dataset_id",
        "row_ordinal",
        "origin",
        "identity",
        "source_membership",
        "impact",
        "comparisons",
        "decision",
    }
)


def _header_counts(
    request: CompanyGroupDraftRequest,
    header: Mapping[str, object],
) -> tuple[tuple[str, int], ...]:
    try:
        if (
            header["source_scope_hash"] != request.acceptance.scope_hash
            or header["mapping_hash"] != request.mapping_hash
            or header["review_hash"] != request.review_hash
            or header["projection_hash"] != request.projection_hash
            or header["ownership_hash"] != request.ownership_hash
            or content_hash(header["order"]) != request.order_hash
            or canonical_json(header["context_plan_hashes"])
            != canonical_json(request.context_plan_hashes)
        ):
            raise ValueError("binding")
        prepared_direct_create_count(header, logical_creates=request.totals.logical_creates)
        values = _sequence(header["model_row_counts"])
        counts = tuple(_count(value) for value in values)
        if (
            len({dataset_id for dataset_id, _ in counts}) != len(counts)
            or sum(value for _, value in counts) != request.row_count
        ):
            raise ValueError("coverage")
        return counts
    except (KeyError, TypeError, ValueError) as error:
        raise MigrationFoundationError(
            "Protected company group draft header changed"
        ) from error


def _sequence(value: object) -> list | tuple:
    if not isinstance(value, (list, tuple)):
        raise TypeError("sequence")
    return value


def _count(value: object) -> tuple[str, int]:
    dataset_id, count = _sequence(value)
    if (
        not isinstance(dataset_id, str)
        or not dataset_id
        or type(count) is not int
        or count < 0
    ):
        raise ValueError("count")
    return dataset_id, count


def _page_keys(
    counts: tuple[tuple[str, int], ...], offset: int, length: int
) -> Iterable[tuple[str, int]]:
    """Skip entire model ranges rather than iterating preceding protected rows."""
    for dataset_id, count in counts:
        if offset >= count:
            offset -= count
            continue
        take = min(count - offset, length)
        for ordinal in range(offset + 1, offset + take + 1):
            yield dataset_id, ordinal
        length -= take
        if not length:
            return
        offset = 0


class ProtectedCompanyGroupDraftStore:
    """Stage immutable encrypted review evidence outside database-owner scopes."""

    def __init__(
        self,
        evidence: ProtectedProjectEvidenceStore,
        *,
        page_bytes: int = _PAGE_BYTES,
    ) -> None:
        if not 1024 <= page_bytes <= MAX_PROJECT_EVIDENCE_BYTES:
            raise ValueError("Invalid company group draft page limit")
        self._evidence = evidence
        self._page_bytes = page_bytes

    def stage(
        self,
        request: CompanyGroupDraftRequest,
        header: Mapping[str, object],
        rows: Iterable[dict[str, object]],
    ) -> CompanyGroupDraftStagedEvidence:
        """Write uniquely owned bounded pages and authenticate the exact review hash."""
        counts = _header_counts(request, header)
        policy = odoo_source_policy(request.authority.odoo_major)
        if policy is None:
            raise MigrationFoundationError(
                "Company group draft destination version is unsupported"
            )
        total_bytes = self._evidence.inventory_bytes(
            request.owner.project_id,
            artifact_kind=_KIND,
        )
        budget = min(
            policy.max_temporary_bytes, policy.max_project_history_bytes - total_bytes
        )
        if budget <= 0:
            raise MigrationFoundationError(
                "Protected company group draft storage budget is exhausted"
            )
        publication = str(uuid4())
        references: list[CompanyGroupDraftArtifactReference] = []
        try:
            pages = self._write_pages(
                request, header, rows, publication, counts, references, budget
            )
            manifest = CompanyGroupDraftManifest(
                request.request_hash, header, pages, request.row_count
            )
            raw = canonical_json(manifest.to_dict()).encode("utf-8")
            if len(raw) > MAX_PROJECT_EVIDENCE_BYTES:
                raise MigrationFoundationError(
                    "Protected company group draft manifest exceeds its limit"
                )
            reference = self._put(request, publication, raw, references, budget)
            return CompanyGroupDraftStagedEvidence(reference, manifest)
        except BaseException as error:
            try:
                self._discard(request.owner.project_id, references)
            except (
                OSError,
                MigrationCutoverError,
                MigrationFoundationError,
                SecretStoreError,
            ) as cleanup_error:
                error.add_note(
                    f"Unpublished group draft cleanup failed: {type(cleanup_error).__name__}"
                )
            raise

    def _write_pages(
        self,
        request: CompanyGroupDraftRequest,
        header: Mapping[str, object],
        rows: Iterable[dict[str, object]],
        publication: str,
        counts: tuple[tuple[str, int], ...],
        references: list[CompanyGroupDraftArtifactReference],
        budget: int,
    ) -> tuple[CompanyGroupDraftPageReference, ...]:
        hasher = CanonicalJsonObjectHasher()
        hasher.add_value("context_plan_hashes", request.context_plan_hashes)
        hasher.add_value("contract_version", 1)
        hasher.add_value("mapping_hash", request.mapping_hash)
        hasher.add_value("order", header["order"])
        hasher.add_value("projection_hash", request.projection_hash)
        hasher.start_array("rows")
        pages = []
        batch: list[dict[str, object]] = []
        size = 0
        expected = _page_keys(counts, 0, request.row_count)
        for (dataset_id, ordinal), row in zip(expected, rows, strict=True):
            if (
                set(row) != _ROW_KEYS
                or row["dataset_id"] != dataset_id
                or row["row_ordinal"] != ordinal
                or not isinstance(decision := row["decision"], Mapping)
            ):
                raise MigrationFoundationError(
                    "Company draft review row coverage changed"
                )
            hasher.add_encoded_array_item(
                canonical_json((dataset_id, ordinal, decision["decision_hash"]))
            )
            row_bytes = len(canonical_json(row).encode("utf-8")) + 1
            if row_bytes + 512 > self._page_bytes:
                raise MigrationFoundationError(
                    "Company group review row exceeds the protected page limit"
                )
            if batch and size + row_bytes + 512 > self._page_bytes:
                pages.append(
                    self._write_page(
                        request, publication, len(pages) + 1, batch, references, budget
                    )
                )
                batch = []
                size = 0
            batch.append(row)
            size += row_bytes
        if batch:
            pages.append(
                self._write_page(
                    request, publication, len(pages) + 1, batch, references, budget
                )
            )
        hasher.end_array()
        if hasher.finish() != request.review_hash:
            raise MigrationFoundationError("Company group draft review meaning changed")
        return tuple(pages)

    def _write_page(
        self,
        request: CompanyGroupDraftRequest,
        publication: str,
        number: int,
        rows: list[dict[str, object]],
        references: list[CompanyGroupDraftArtifactReference],
        budget: int,
    ) -> CompanyGroupDraftPageReference:
        raw = canonical_json(
            {
                "contract_version": 1,
                "request_hash": request.request_hash,
                "page_number": number,
                "rows": rows,
            }
        ).encode("utf-8")
        if len(raw) > self._page_bytes:
            raise MigrationFoundationError(
                "Company group draft exceeds the protected page limit"
            )
        reference = self._put(
            request,
            str(uuid5(UUID(publication), f"page:{number}")),
            raw,
            references,
            budget,
        )
        return CompanyGroupDraftPageReference(number, len(rows), reference)

    def _put(
        self,
        request: CompanyGroupDraftRequest,
        artifact_id: str,
        raw: bytes,
        references: list[CompanyGroupDraftArtifactReference],
        budget: int,
    ) -> CompanyGroupDraftArtifactReference:
        # Reserve overhead before writing; then account for actual encrypted size.
        if sum(item.size_bytes for item in references) + len(raw) + 64 > budget:
            raise MigrationFoundationError(
                "Protected company group draft storage budget is exhausted"
            )
        logical_hash = "sha256:" + sha256(raw).hexdigest()
        stored = self._evidence.put_artifact(
            request.owner.project_id,
            artifact_kind=_KIND,
            artifact_id=artifact_id,
            logical_hash=logical_hash,
            payload=raw,
        )
        reference = CompanyGroupDraftArtifactReference(
            artifact_id,
            logical_hash,
            stored.artifact_hash,
            stored.size_bytes,
        )
        references.append(reference)
        return reference

    def discard_unpublished(
        self,
        project_id: str,
        staged: CompanyGroupDraftStagedEvidence,
    ) -> None:
        """Delete only this caller's uniquely staged, proven-unpublished bytes."""
        self._discard(
            project_id,
            [staged.reference, *(page.artifact for page in staged.manifest.pages)],
        )

    def _discard(
        self,
        project_id: str,
        references: Iterable[CompanyGroupDraftArtifactReference],
    ) -> None:
        for item in references:
            self._evidence.discard_unpublished_artifact(
                project_id,
                artifact_kind=_KIND,
                artifact_id=item.artifact_id,
                logical_hash=item.logical_hash,
                expected_artifact_hash=item.artifact_hash,
            )

    def read_manifest(
        self, revision: CompanyGroupDraftRevision
    ) -> CompanyGroupDraftManifest:
        """Authenticate the immutable receipt's protected manifest and exact coverage."""
        request = revision.request
        manifest = CompanyGroupDraftManifest.from_dict(
            self._read(request, revision.manifest)
        )
        if (
            manifest.request_hash != request.request_hash
            or manifest.row_count != request.row_count
            or revision.manifest.artifact_id
            in {page.artifact.artifact_id for page in manifest.pages}
        ):
            raise MigrationFoundationError(
                "Protected company group draft manifest changed"
            )
        _header_counts(request, manifest.header)
        return manifest

    def read_page(
        self,
        revision: CompanyGroupDraftRevision,
        manifest: CompanyGroupDraftManifest,
        page_number: int,
    ) -> tuple[dict[str, object], ...]:
        """Read one authenticated page, never use a partial read as an execution plan."""
        request = revision.request
        if (
            manifest.request_hash != request.request_hash
            or content_hash(manifest.to_dict()) != revision.manifest.logical_hash
            or type(page_number) is not int
            or not 1 <= page_number <= len(manifest.pages)
        ):
            raise MigrationFoundationError(
                "Protected company group draft page is unavailable"
            )
        reference = manifest.pages[page_number - 1]
        payload = self._read(request, reference.artifact)
        try:
            rows = tuple(_sequence(payload["rows"]))
            if (
                set(payload)
                != {"contract_version", "request_hash", "page_number", "rows"}
                or type(payload["contract_version"]) is not int
                or payload["contract_version"] != 1
                or payload["request_hash"] != request.request_hash
                or payload["page_number"] != page_number
                or len(rows) != reference.row_count
            ):
                raise ValueError("page")
            first = sum(item.row_count for item in manifest.pages[: page_number - 1])
            expected = _page_keys(
                _header_counts(request, manifest.header), first, reference.row_count
            )
            for (dataset_id, ordinal), row in zip(expected, rows, strict=True):
                if (
                    not isinstance(row, dict)
                    or set(row) != _ROW_KEYS
                    or row["dataset_id"] != dataset_id
                    or row["row_ordinal"] != ordinal
                ):
                    raise ValueError("row")
            return rows
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationFoundationError(
                "Protected company group draft page changed"
            ) from error

    def _read(
        self,
        request: CompanyGroupDraftRequest,
        reference: CompanyGroupDraftArtifactReference,
    ) -> dict:
        key = self._evidence.artifact_storage_key(
            request.owner.project_id,
            artifact_kind=_KIND,
            artifact_id=reference.artifact_id,
            logical_hash=reference.logical_hash,
        )
        raw = self._evidence.read(
            request.owner.project_id,
            storage_key=key,
            logical_hash=reference.logical_hash,
            expected_artifact_hash=reference.artifact_hash,
        )
        try:
            payload = json.loads(raw)
            if (
                not isinstance(payload, dict)
                or len(raw) > MAX_PROJECT_EVIDENCE_BYTES
                or content_hash(payload) != reference.logical_hash
            ):
                raise ValueError("integrity")
            return payload
        except (TypeError, ValueError) as error:
            raise MigrationFoundationError(
                "Protected company group draft evidence changed"
            ) from error
