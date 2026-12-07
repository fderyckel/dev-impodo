"""Public, value-free manifest for a complete company-scoped capture set."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

from impodo.domain.odoo.company_scoped_capture import (
    CompanyRelationshipValues,
    CompanyScalarValues,
    OdooCompanyCaptureSelection,
    OdooCompanyContextProof,
    OdooCompanyModelSpec,
    OdooCompanyScalarRule,
    OdooCompanyScopedCapturePlan,
)
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo_capture import (
    MAX_ODOO_CAPTURE_ROOT_DATASETS,
    odoo_capture_candidate_type,
    odoo_column_stable_key,
)
from impodo.domain.odoo_source_capture import (
    OdooCaptureFieldProjection,
    OdooCaptureRelationshipProjection,
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureConsistencyError,
)
from impodo.domain.odoo_source_policy import odoo_source_policy, odoo_source_policy_hash
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.workspace.contracts import SourceDatasetColumn

COMPANY_CAPTURE_MANIFEST_KEY = "company_capture"
COMPANY_CAPTURE_MANIFEST_VERSION = 3
COMPANY_CAPTURE_INTERNAL_ANCHOR = "__impodo_company_capture_row"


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
class CompanyCaptureSchemaReference:
    """Authenticated reference to one protected reviewed model schema."""

    logical_hash: str
    artifact_hash: str
    size_bytes: int

    def __post_init__(self) -> None:
        require_hash(self.logical_hash, "company_capture_schema_hash")
        require_hash(self.artifact_hash, "company_capture_schema_artifact_hash")
        if type(self.size_bytes) is not int or self.size_bytes < 1:
            raise MigrationFoundationError("Company schema artifact size is invalid")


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
    context_high_water_hash: str
    reviewed_selection: OdooCompanyCaptureSelection
    scoped_fields: tuple[str, ...]
    relationship_fields: tuple[str, ...]
    scalar_rules: tuple[tuple[str, str, str], ...]
    relationship_rules: tuple[tuple[str, str, str, str | None], ...]
    membership_field: str | None
    snapshot_hash: str
    snapshot_artifact_hash: str
    schema: CompanyCaptureSchemaReference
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
            self.context_high_water_hash,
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
            or self.reviewed_selection.model != self.model
            or tuple(name for name, _, _ in self.scalar_rules)
            != self.reviewed_selection.field_names
            or set(self.relationship_fields)
            != (
                set(self.reviewed_selection.relationship_names)
                | (
                    {self.membership_field}
                    if self.membership_field is not None
                    else set()
                )
            )
            or (
                self.reviewed_selection.membership_field is not None
                and self.reviewed_selection.membership_field != self.membership_field
            )
            or (
                self.reviewed_selection.no_direct_membership
                and self.membership_field is not None
            )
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
            or self.protected_size_bytes > policy.max_snapshot_bytes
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
    def protected_size_bytes(self) -> int:
        """Count encrypted schema and observation artifacts in the model budget."""
        return self.schema.size_bytes + sum(page.size_bytes for page in self.pages)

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
        return {"contract_version": COMPANY_CAPTURE_MANIFEST_VERSION, **asdict(self)}

    def reconstruct_plan(
        self, source: OdooSourceBinding
    ) -> OdooCompanyScopedCapturePlan:
        """Reconstruct the exact reviewed plan, not a new inferred selection."""
        if (
            source.model != self.model
            or source.capture_selection_hash != self.plan_hash
            or source.context_hash != self.context_hashes[0]
            or source.policy_hash != odoo_source_policy_hash(self.odoo_major)
        ):
            raise MigrationFoundationError(
                "Company capture source proof changed; capture again"
            )
        plan = OdooCompanyScopedCapturePlan(
            self.data_version_id,
            self.scope_hash,
            self.plan_revision,
            self.odoo_major,
            self.reviewed_selection,
            OdooCompanyModelSpec(
                self.model,
                tuple(
                    OdooCompanyScalarRule(
                        OdooCaptureFieldProjection(name, field_type),
                        OdooCompanyValueScope(scope),
                    )
                    for name, field_type, scope in self.scalar_rules
                ),
                tuple(
                    OdooCaptureRelationshipProjection(name, kind, model, inverse)
                    for name, kind, model, inverse in self.relationship_rules
                ),
                self.membership_field,
                source.schema_scope_hash,
            ),
            tuple(
                OdooCompanyContextProof(
                    source.connection_target_hash,
                    source.read_principal_hash,
                    source.read_permission_hash,
                    context_hash,
                    source.schema_scope_hash,
                )
                for context_hash in self.context_hashes
            ),
        )
        if plan.content_hash != self.plan_hash:
            raise MigrationFoundationError(
                "Company capture reviewed plan changed; capture again"
            )
        return plan

    @classmethod
    def from_dict(cls, raw: object) -> OdooCompanyCaptureManifest:
        """Restore exact portable fields, rejecting incomplete or retired shapes."""
        if not isinstance(raw, dict):
            raise MigrationFoundationError("Company capture manifest is invalid")
        if raw.get("contract_version") != COMPANY_CAPTURE_MANIFEST_VERSION:
            raise MigrationFoundationError(
                "Company capture evidence uses a retired contract. Create a fresh Data version, reselect the companies and capture again."
            )
        try:
            payload = dict(raw)
            del payload["contract_version"]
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
            selection = dict(payload["reviewed_selection"])
            for name in ("field_names", "relationship_names", "company_scoped_fields"):
                selection[name] = tuple(selection[name])
            payload["reviewed_selection"] = OdooCompanyCaptureSelection(**selection)
            payload["schema"] = CompanyCaptureSchemaReference(**payload["schema"])
            payload["pages"] = tuple(
                CompanyCapturePageReference(**item) for item in payload["pages"]
            )
            result = cls(**payload)
            if canonical_json(result.to_dict()) != canonical_json(raw):
                raise ValueError("Invalid manifest shape")
            return result
        except (
            TypeError,
            ValueError,
            KeyError,
            IndexError,
            OdooSourceCaptureConfigurationError,
            OdooSourceCaptureConsistencyError,
        ) as error:
            raise MigrationFoundationError(
                "Company capture manifest is invalid"
            ) from error


def company_capture_columns(
    plan: OdooCompanyScopedCapturePlan,
) -> tuple[SourceDatasetColumn, ...]:
    """Derive exact shared snapshot columns from the reviewed plan."""
    shared = frozenset(plan.spec.shared_fields)
    if not shared:
        # The standard snapshot contract needs a column. The internal ordinal
        # anchor supplies no Odoo identity or mapping value.
        return (
            SourceDatasetColumn(
                1, COMPANY_CAPTURE_INTERNAL_ANCHOR, "internal-company-row", "integer"
            ),
        )
    return tuple(
        SourceDatasetColumn(
            index,
            field.name,
            odoo_column_stable_key(plan.spec.model, field.name),
            odoo_capture_candidate_type(field.field_type),
        )
        for index, field in enumerate(
            (
                rule.projection
                for rule in plan.spec.scalars
                if rule.projection.name in shared
            ),
            1,
        )
    )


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
