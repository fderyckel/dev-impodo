"""Public, value-free manifest for a complete company-scoped capture set."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

from impodo.domain.odoo.company_scoped_capture import (
    CompanyRelationshipValues,
    CompanyScalarValues,
)
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo_capture import MAX_ODOO_CAPTURE_ROOT_DATASETS
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash

COMPANY_CAPTURE_MANIFEST_KEY = "company_capture"


@dataclass(frozen=True, slots=True)
class CompanyCapturePageReference:
    """One authenticated, bounded Parquet page of restricted observations."""

    logical_hash: str
    artifact_hash: str
    row_count: int
    size_bytes: int

    def __post_init__(self) -> None:
        require_hash(self.logical_hash, "company_capture_page_hash")
        require_hash(self.artifact_hash, "company_capture_artifact_hash")
        if type(self.row_count) is not int or self.row_count < 1:
            raise MigrationFoundationError("Company observation page count is invalid")
        if type(self.size_bytes) is not int or self.size_bytes < 1:
            raise MigrationFoundationError("Company observation page size is invalid")


@dataclass(frozen=True, slots=True)
class OdooCompanyCaptureManifest:
    """Bind one uniquely captured model and every context to a complete draft set.

    Source IDs, company IDs, scalar values and relationships never enter the
    manifest. Only field names, counts, scope/proof hashes and authenticated
    artifact references appear in the public source package.
    """

    publication_id: str
    project_id: str
    data_version_id: str
    dataset_id: str
    model: str
    odoo_major: int
    scope_hash: str
    plan_hash: str
    plan_revision: int
    set_plan_hashes: tuple[str, ...]
    context_hashes: tuple[str, ...]
    context_row_counts: tuple[int, ...]
    context_digests: tuple[str, ...]
    scoped_fields: tuple[str, ...]
    relationship_fields: tuple[str, ...]
    scalar_rules: tuple[tuple[str, str, str], ...]
    relationship_rules: tuple[tuple[str, str, str, str | None], ...]
    membership_field: str | None
    snapshot_hash: str
    snapshot_artifact_hash: str
    pages: tuple[CompanyCapturePageReference, ...]
    internal_anchor: bool

    def __post_init__(self) -> None:
        require_uuid(self.publication_id, "publication_id")
        require_uuid(self.project_id, "project_id")
        require_uuid(self.data_version_id, "data_version_id")
        require_revision(self.plan_revision, "company_capture_plan_revision")
        for value in (
            self.scope_hash,
            self.plan_hash,
            self.snapshot_hash,
            self.snapshot_artifact_hash,
            *self.set_plan_hashes,
            *self.context_hashes,
            *self.context_digests,
        ):
            require_hash(value, "company_capture_evidence_hash")
        policy = odoo_source_policy(self.odoo_major)
        if (
            policy is None
            or not self.set_plan_hashes
            or len(self.set_plan_hashes) > MAX_ODOO_CAPTURE_ROOT_DATASETS
            or self.set_plan_hashes != tuple(sorted(set(self.set_plan_hashes)))
            or self.plan_hash not in self.set_plan_hashes
            or not self.context_hashes
            or len(set(self.context_hashes)) != len(self.context_hashes)
            or len(self.context_row_counts) != len(self.context_hashes)
            or len(self.context_digests) != len(self.context_hashes)
            or any(
                type(value) is not int or value < 0 for value in self.context_row_counts
            )
            or sum(self.context_row_counts) > policy.max_rows
            or any(value > self.row_count for value in self.context_row_counts)
            or len({name for name, _, _ in self.scalar_rules}) != len(self.scalar_rules)
            or any(
                field_type not in policy.capture_field_types
                or scope not in tuple(OdooCompanyValueScope)
                for _, field_type, scope in self.scalar_rules
            )
            or tuple(
                name
                for name, _, scope in self.scalar_rules
                if scope != OdooCompanyValueScope.SHARED
            )
            != self.scoped_fields
            or tuple(name for name, _, _, _ in self.relationship_rules)
            != self.relationship_fields
            or any(
                kind not in policy.capture_relationship_types
                for _, kind, _, _ in self.relationship_rules
            )
            or len(self.relationship_rules) > policy.max_relationship_fields
            or self.internal_anchor
            == any(
                scope == OdooCompanyValueScope.SHARED
                for _, _, scope in self.scalar_rules
            )
            or len(set(self.scoped_fields)) != len(self.scoped_fields)
            or len(set(self.relationship_fields)) != len(self.relationship_fields)
            or self.membership_field is not None
            and self.membership_field not in self.relationship_fields
            or type(self.internal_anchor) is not bool
            or sum(page.row_count for page in self.pages) != self.protected_row_count
            or any(page.row_count > policy.page_size for page in self.pages)
            or sum(page.size_bytes for page in self.pages) > policy.max_snapshot_bytes
        ):
            raise MigrationFoundationError("Company capture manifest is incomplete")

    @property
    def row_count(self) -> int:
        """Return the unique model row count (the selected broad read)."""
        return self.context_row_counts[0]

    @property
    def protected_row_count(self) -> int:
        """Count physical broad rows plus visible singleton observations."""
        return self.row_count + (
            sum(self.context_row_counts[1:])
            if len(self.context_row_counts) > 1
            else self.row_count
        )

    @property
    def capture_set_hash(self) -> str:
        """Bind every reviewed model plan to this draft and company authority."""
        return company_capture_set_hash(
            self.scope_hash,
            self.plan_revision,
            self.set_plan_hashes,
            self.publication_id,
        )

    def to_dict(self) -> dict[str, object]:
        """Encode the public current manifest contract."""
        return {"contract_version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, raw: object) -> OdooCompanyCaptureManifest:
        """Restore exact portable fields, rejecting incomplete or retired shapes."""
        if not isinstance(raw, dict):
            raise MigrationFoundationError("Company capture manifest is invalid")
        try:
            payload = dict(raw)
            if payload.pop("contract_version") != 1:
                raise ValueError("Invalid contract version")
            for name in (
                "set_plan_hashes",
                "context_hashes",
                "context_row_counts",
                "context_digests",
                "scoped_fields",
                "relationship_fields",
            ):
                payload[name] = tuple(payload[name])
            for name in ("scalar_rules", "relationship_rules"):
                payload[name] = tuple(tuple(rule) for rule in payload[name])
            payload["pages"] = tuple(
                CompanyCapturePageReference(**item) for item in payload["pages"]
            )
            result = cls(**payload)
            if canonical_json(result.to_dict()) != canonical_json(raw):
                raise ValueError("Invalid manifest shape")
            return result
        except (TypeError, ValueError, KeyError, IndexError) as error:
            raise MigrationFoundationError(
                "Company capture manifest is invalid"
            ) from error


@dataclass(frozen=True, slots=True, repr=False)
class CompanyCaptureFact:
    """Protected typed row: None context denotes broad origin/relationships."""

    row_ordinal: int
    record_id: int
    company_id: int | None
    write_date: datetime | None
    values: CompanyScalarValues
    relationships: CompanyRelationshipValues


def company_capture_set_hash(
    scope_hash: str,
    plan_revision: int,
    plan_hashes: tuple[str, ...],
    publication_id: str,
) -> str:
    """Use the same selection-set identity for every published model snapshot."""
    return content_hash(
        {
            "company_scope": scope_hash,
            "plan_revision": plan_revision,
            "plans": plan_hashes,
            "publication": publication_id,
        }
    )
