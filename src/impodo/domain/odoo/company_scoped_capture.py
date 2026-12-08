"""Model-neutral company capture plans, qualified projections and protected facts."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from hashlib import sha256
from uuid import UUID, uuid5

from impodo.domain.odoo.company import odoo_company_context_hash
from impodo.domain.odoo.company_capture_rules import (
    company_rule_metadata_fields,
    select_company_value_scope,
)
from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.odoo.company_transfer import (
    OdooCompanyValueScope,
    qualified_company_transfer_major,
)
from impodo.domain.odoo.contracts import MetadataSnapshot
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_capture import OdooCaptureConsistency, OdooCaptureFilterPolicy
from impodo.domain.odoo_source_capture import (
    CaptureScalar,
    OdooCaptureFieldProjection,
    OdooCaptureRelationshipProjection,
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureConsistencyError,
    OdooSourceCaptureRequest,
    is_odoo_capture_relationship_field,
    is_odoo_capture_value_field,
    is_odoo_capture_write_date_field,
)
from impodo.domain.odoo_source_policy import odoo_source_policy, odoo_source_policy_hash
from impodo.domain.project.foundation import (
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.models import (
    FieldMetadata,
    OdooReadIdentity,
    ProtectedOdooReadContext,
)
from impodo.domain.workspace.contracts import SchemaField

_MODEL = re.compile(r"[a-z_][a-z0-9_.]{0,127}")
_FIELD = re.compile(r"[a-z_][a-z0-9_]{0,127}")
CompanyScalarValues = tuple[tuple[str, CaptureScalar], ...]
CompanyRelationshipValues = tuple[tuple[str, tuple[int, ...]], ...]


class CompanyContextDigest:
    """Hash the exact retained facts of a company context in origin order."""

    def __init__(self) -> None:
        self._digest = sha256()

    def add(
        self,
        identifier: int,
        write_date: datetime | None,
        values: CompanyScalarValues,
        relationships: CompanyRelationshipValues,
    ) -> None:
        """Canonicalize typed scalars identically on capture and acceptance."""
        self._digest.update(
            canonical_json(
                (
                    identifier,
                    write_date,
                    tuple(
                        (name, value.isoformat() if isinstance(value, date) else value)
                        for name, value in values
                    ),
                    relationships,
                )
            ).encode("utf-8")
            + b"\n"
        )

    def hexdigest(self) -> str:
        """Return the canonical context digest, including an empty context."""
        return "sha256:" + self._digest.hexdigest()


def company_capture_contexts(
    scope: OdooSourceCompanyScope,
) -> tuple[ProtectedOdooReadContext, ...]:
    """Read broad selected membership once and then each selected singleton."""
    wide = scope.choice.selected.context
    if len(wide.allowed_company_ids) == 1:
        return (wide,)
    return (
        wide,
        *(
            ProtectedOdooReadContext(value, (value,))
            for value in wide.allowed_company_ids
        ),
    )


@dataclass(frozen=True, slots=True)
class OdooCompanyCaptureSelection:
    """The reviewed model and fields; never an arbitrary RPC method or domain."""

    model: str
    field_names: tuple[str, ...]
    relationship_names: tuple[str, ...] = ()
    membership_field: str | None = None
    company_scoped_fields: tuple[str, ...] = ()
    no_direct_membership: bool = False

    def __post_init__(self) -> None:
        if (
            _MODEL.fullmatch(self.model) is None
            or not self.field_names
            or any(
                _FIELD.fullmatch(name) is None or name in {"id", "write_date"}
                for name in (*self.field_names, *self.relationship_names)
            )
            or len(set(self.field_names)) != len(self.field_names)
            or len(set(self.relationship_names)) != len(self.relationship_names)
            or set(self.field_names).intersection(self.relationship_names)
            or (
                self.membership_field is not None
                and _FIELD.fullmatch(self.membership_field) is None
            )
            or self.membership_field in self.field_names
            or type(self.no_direct_membership) is not bool
            or (self.no_direct_membership and self.membership_field is not None)
            or len(set(self.company_scoped_fields)) != len(self.company_scoped_fields)
            or not set(self.company_scoped_fields).issubset(self.field_names)
        ):
            raise OdooSourceCaptureConfigurationError(
                "The company capture selection is invalid."
            )
        object.__setattr__(self, "field_names", tuple(sorted(self.field_names)))
        object.__setattr__(
            self, "relationship_names", tuple(sorted(self.relationship_names))
        )
        object.__setattr__(
            self, "company_scoped_fields", tuple(sorted(self.company_scoped_fields))
        )


@dataclass(frozen=True, slots=True)
class OdooCompanyScalarRule:
    """One qualified scalar projection and its interpretation across contexts."""

    projection: OdooCaptureFieldProjection
    scope: OdooCompanyValueScope


@dataclass(frozen=True, slots=True)
class OdooCompanyModelSpec:
    """Shared metadata-driven contract for any selected model."""

    model: str
    scalars: tuple[OdooCompanyScalarRule, ...]
    relationships: tuple[OdooCaptureRelationshipProjection, ...]
    membership_field: str | None
    schema_hash: str

    @property
    def readable_models(self) -> tuple[str, ...]:
        """Bind the model and exact related-model read permissions."""
        return tuple(
            sorted(
                {
                    self.model,
                    "res.company",
                    *(item.relation_model for item in self.relationships),
                }
            )
        )

    @property
    def shared_fields(self) -> tuple[str, ...]:
        return tuple(
            rule.projection.name
            for rule in self.scalars
            if rule.scope is OdooCompanyValueScope.SHARED
        )

    @property
    def scoped_fields(self) -> tuple[OdooCompanyScalarRule, ...]:
        return tuple(
            rule
            for rule in self.scalars
            if rule.scope is not OdooCompanyValueScope.SHARED
        )

    def projection(
        self, context: ProtectedOdooReadContext
    ) -> tuple[OdooCaptureFieldProjection, ...]:
        """Only singletons interpret scoped values; broad reads keep shared facts."""
        if len(context.allowed_company_ids) == 1:
            return tuple(rule.projection for rule in self.scalars)
        shared = tuple(
            rule.projection
            for rule in self.scalars
            if rule.scope is OdooCompanyValueScope.SHARED
        )
        # The existing bounded page contract needs a scalar column. If every
        # selected value is scoped, read one anchor without treating it as shared.
        return shared or (self.scalars[0].projection,)

    def digest_fields(self, context: ProtectedOdooReadContext) -> tuple[str, ...]:
        """Only hash facts that enter the retained snapshot or observations.

        An all-scoped model uses a technical scalar anchor on a broad read.
        Its broad value is not a shared observation; its actual singleton
        values are retained and hashed in their own contexts instead.
        """
        if len(context.allowed_company_ids) == 1:
            return tuple(rule.projection.name for rule in self.scalars)
        return self.shared_fields


def _membership_field(
    selection: OdooCompanyCaptureSelection, fields: Mapping[str, FieldMetadata]
) -> str | None:
    names = (
        (selection.membership_field,)
        if selection.membership_field is not None
        else tuple(
            name
            for name in ("company_id", "company_ids")
            if name in fields and fields[name].relation == "res.company"
        )
    )
    if selection.no_direct_membership:
        if names:
            raise OdooSourceCaptureConfigurationError(
                "The model declares a company membership field. Review that relationship."
            )
        return None
    if len(names) > 1:
        raise OdooSourceCaptureConfigurationError(
            "The model has multiple company membership fields. Review its company relationship."
        )
    if not names:
        if any(
            value.relation == "res.company" and value.type in ("many2one", "many2many")
            for value in fields.values()
        ):
            raise OdooSourceCaptureConfigurationError(
                "The model has a company relationship with no qualified membership rule. Review its company relationship."
            )
        return None
    name = names[0]
    if not is_company_membership_field(fields.get(name)):
        raise OdooSourceCaptureConfigurationError(
            "The company membership field is not supported."
        )
    return name


def is_company_membership_field(value: FieldMetadata | None) -> bool:
    """Require a qualified direct company assignment or membership list."""
    return (
        value is not None
        and value.relation == "res.company"
        and value.type in ("many2one", "many2many")
        and value.stored is True
        and value.related is not True
        and value.company_dependent is False
        and value.exportable is True
    )


def qualify_company_model(
    scope: OdooSourceCompanyScope,
    selection: OdooCompanyCaptureSelection,
    metadata: MetadataSnapshot,
) -> tuple[OdooCompanyModelSpec, CompanyCaptureModelSchema]:
    """Qualify the complete actual source metadata and reviewed capture contract."""
    major = scope.choice.selected.odoo_major
    if (
        not metadata.complete
        or metadata.fingerprint.target_hash
        != scope.choice.selected.identity.target_hash
        or qualified_company_transfer_major(metadata.fingerprint.odoo_version) != major
        or set(metadata.models) != {selection.model}
    ):
        raise OdooSourceCaptureConsistencyError(
            "The source model or company access changed."
        )
    if "Odoo unique-constraint access unavailable" in metadata.limitations:
        raise OdooSourceCaptureConfigurationError(
            "The complete model constraint metadata is unavailable. Check source access."
        )
    schema = CompanyCaptureModelSchema.from_model_metadata(
        major, metadata.models[selection.model]
    )
    return qualify_company_schema(scope, selection, schema), schema


def qualify_company_schema(
    scope: OdooSourceCompanyScope,
    selection: OdooCompanyCaptureSelection,
    schema: CompanyCaptureModelSchema,
) -> OdooCompanyModelSpec:
    """Recompute the capture contract from exact protected reviewed metadata."""
    major = scope.choice.selected.odoo_major
    if schema.odoo_major != major or schema.model != selection.model:
        raise OdooSourceCaptureConsistencyError(
            "The source model or company access changed."
        )
    reviewed = scope.authoring.model(selection.model) if scope.authoring is not None else None
    if reviewed is not None:
        reviewed.require_selection(selection)
        reviewed.require_structure(schema.to_schema_model())
    fields = {value.name: value for value in schema.fields}
    membership = _membership_field(selection, fields)
    relation_names = set(selection.relationship_names)
    if membership is not None:
        relation_names.add(membership)
    bound_names = {
        "write_date",
        *selection.field_names,
        *relation_names,
        *company_rule_metadata_fields(selection.model, selection.field_names),
    }
    views = {
        name: SchemaField(**asdict(fields[name]))
        for name in bound_names
        if name in fields
    }
    if not is_odoo_capture_write_date_field(views.get("write_date")):
        raise OdooSourceCaptureConfigurationError(
            "The model change dates are unavailable."
        )
    scalars: list[OdooCompanyScalarRule] = []
    for name in selection.field_names:
        value = fields.get(name)
        if value is None or not is_odoo_capture_value_field(views.get(name)):
            raise OdooSourceCaptureConfigurationError(
                f"The selected field {name} is not eligible for capture."
            )
        value_scope = select_company_value_scope(
            major, selection.model, value, fields, membership
        )
        if (
            value_scope is OdooCompanyValueScope.SHARED
            and name in selection.company_scoped_fields
        ):
            value_scope = OdooCompanyValueScope.COMPANY
        scalars.append(
            OdooCompanyScalarRule(
                OdooCaptureFieldProjection(name, value.type), value_scope
            )
        )
    relationships = _qualify_relationships(fields, views, relation_names)
    spec = OdooCompanyModelSpec(
        selection.model,
        tuple(scalars),
        relationships,
        membership,
        content_hash(
            {
                "odoo_major": major,
                "model": selection.model,
                "contract_version": 2,
                "reviewed_schema_hash": schema.content_hash,
                "membership": membership,
                "scalars": [asdict(rule) for rule in scalars],
                "relationships": [asdict(rule) for rule in relationships],
            }
        ),
    )
    if reviewed is not None:
        reviewed.require_spec(spec)
    return spec


def _qualify_relationships(
    fields: Mapping[str, FieldMetadata],
    views: Mapping[str, SchemaField],
    names: set[str],
) -> tuple[OdooCaptureRelationshipProjection, ...]:
    relationships: list[OdooCaptureRelationshipProjection] = []
    for name in sorted(names):
        value = fields.get(name)
        if (
            value is None
            or value.relation is None
            or not is_odoo_capture_relationship_field(
                views.get(name), selected_models={value.relation}
            )
        ):
            raise OdooSourceCaptureConfigurationError(
                f"The selected relationship {name} is not eligible for capture."
            )
        relationships.append(
            OdooCaptureRelationshipProjection(
                name, value.type, value.relation, value.relation_field
            )
        )
    return tuple(relationships)


@dataclass(frozen=True, slots=True)
class OdooCompanyContextProof:
    """Stable non-secret read identity and metadata evidence for one context."""

    target_hash: str
    principal_hash: str
    permission_hash: str
    context_hash: str
    schema_hash: str

    def __post_init__(self) -> None:
        for name in (
            "target_hash",
            "principal_hash",
            "permission_hash",
            "context_hash",
            "schema_hash",
        ):
            require_hash(getattr(self, name), name)


def qualify_company_read_identity(
    scope: OdooSourceCompanyScope,
    context: ProtectedOdooReadContext,
    identity: OdooReadIdentity,
    spec: OdooCompanyModelSpec,
) -> OdooCompanyContextProof:
    """Verify the exact authenticated scope and qualified model permissions."""
    selected = scope.choice.selected
    if (
        context not in company_capture_contexts(scope)
        or identity.target_hash != selected.identity.target_hash
        or identity.principal_hash != selected.identity.principal_hash
        or identity.readable_models != spec.readable_models
        or identity.context_hash
        != odoo_company_context_hash(
            context.primary_company_id, context.allowed_company_ids
        )
    ):
        raise OdooSourceCaptureConsistencyError(
            "The source model or company access changed."
        )
    return OdooCompanyContextProof(
        identity.target_hash,
        identity.principal_hash,
        identity.permission_hash,
        identity.context_hash,
        spec.schema_hash,
    )


@dataclass(frozen=True, slots=True)
class OdooCompanyCaptureProbe:
    """Qualification of the model and one exact company context."""

    spec: OdooCompanyModelSpec
    proof: OdooCompanyContextProof
    schema: CompanyCaptureModelSchema = field(repr=False)


@dataclass(frozen=True, slots=True)
class OdooCompanyScopedCapturePlan:
    """Pin one model, draft scope, revision, projection and all contexts."""

    data_version_id: str
    scope_hash: str
    package_revision: int
    odoo_major: int
    selection: OdooCompanyCaptureSelection
    spec: OdooCompanyModelSpec
    contexts: tuple[OdooCompanyContextProof, ...]

    def __post_init__(self) -> None:
        require_uuid(self.data_version_id, "data_version_id")
        require_hash(self.scope_hash, "company_scope_hash")
        require_revision(self.package_revision, "package_revision")
        if (
            odoo_source_policy(self.odoo_major) is None
            or self.selection.model != self.spec.model
            or not self.contexts
            or len({proof.context_hash for proof in self.contexts})
            != len(self.contexts)
            or len(
                {
                    (
                        proof.target_hash,
                        proof.principal_hash,
                        proof.permission_hash,
                        proof.schema_hash,
                    )
                    for proof in self.contexts
                }
            )
            != 1
            or any(
                proof.schema_hash != self.spec.schema_hash for proof in self.contexts
            )
        ):
            raise OdooSourceCaptureConsistencyError(
                "The model context metadata or access differs."
            )

    @property
    def content_hash(self) -> str:
        """Bind the model and exact plan without protected company IDs."""
        return content_hash(
            {
                "contract_version": 1,
                **asdict(self),
                "policy_hash": odoo_source_policy_hash(self.odoo_major),
            }
        )

    def require_scope(self, scope: OdooSourceCompanyScope) -> None:
        """Reject stale or widened scope before any planned business read."""
        selected = scope.choice.selected
        if (
            scope.data_version_id != self.data_version_id
            or scope.content_hash != self.scope_hash
            or selected.odoo_major != self.odoo_major
            or tuple(proof.context_hash for proof in self.contexts)
            != tuple(
                odoo_company_context_hash(
                    context.primary_company_id, context.allowed_company_ids
                )
                for context in company_capture_contexts(scope)
            )
            or any(
                proof.target_hash != selected.identity.target_hash
                or proof.principal_hash != selected.identity.principal_hash
                for proof in self.contexts
            )
        ):
            raise OdooSourceCaptureConsistencyError(
                "The source company choice changed. Review the capture plan again."
            )

        if scope.authoring is not None:
            reviewed = scope.authoring.model(self.selection.model)
            reviewed.require_selection(self.selection)
            reviewed.require_spec(self.spec)

    def requests(
        self, scope: OdooSourceCompanyScope
    ) -> tuple[OdooSourceCaptureRequest, ...]:
        """Build all bounded requests from one verified plan."""
        self.require_scope(scope)
        plan_hash = self.content_hash
        return tuple(
            self._request(context, proof, plan_hash)
            for context, proof in zip(
                company_capture_contexts(scope), self.contexts, strict=True
            )
        )

    def _request(
        self,
        context: ProtectedOdooReadContext,
        proof: OdooCompanyContextProof,
        plan_hash: str,
    ) -> OdooSourceCaptureRequest:
        policy = odoo_source_policy(self.odoo_major)
        policy_hash = odoo_source_policy_hash(self.odoo_major)
        if policy is None or policy_hash is None:
            raise OdooSourceCaptureConfigurationError(
                "The model source policy is unavailable."
            )
        return OdooSourceCaptureRequest(
            data_version_id=self.data_version_id,
            selection_id=str(
                uuid5(UUID(self.data_version_id), plan_hash + proof.context_hash)
            ),
            selection_version=self.package_revision,
            selection_hash=plan_hash,
            policy_hash=policy_hash,
            model=self.spec.model,
            projection=self.spec.projection(context),
            filter_clauses=(),
            filter_policy=OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS,
            schema_model_names=self.spec.readable_models,
            maximum_rows=policy.max_rows,
            page_size=policy.page_size,
            max_sample_rows=policy.max_sample_rows,
            max_request_bytes=policy.max_request_bytes,
            max_response_bytes=policy.max_response_bytes,
            max_value_bytes=policy.max_value_bytes,
            max_row_bytes=policy.max_row_bytes,
            max_snapshot_bytes=policy.max_snapshot_bytes,
            expected_connection_target_hash=proof.target_hash,
            expected_schema_scope_hash=proof.schema_hash,
            expected_read_principal_hash=proof.principal_hash,
            expected_read_permission_hash=proof.permission_hash,
            expected_context_hash=proof.context_hash,
            consistency=OdooCaptureConsistency.KEYSET_HIGH_WATER_INTERVAL,
            target_instance_assurance=policy.target_instance_assurance,
            relationship_projection=self.spec.relationships,
        )


@dataclass(frozen=True, slots=True, repr=False)
class OdooCompanyObservation:
    """One visible company context; a present field with None is an observed blank."""

    company_id: int
    values: CompanyScalarValues
    relationships: CompanyRelationshipValues


@dataclass(frozen=True, slots=True, repr=False)
class OdooCapturedCompanyRecord:
    """One protected physical record; company membership is not visibility."""

    record_id: int
    write_date: datetime | None
    shared_values: CompanyScalarValues
    broad_relationships: CompanyRelationshipValues
    observations: tuple[OdooCompanyObservation, ...]


@dataclass(frozen=True, slots=True)
class OdooCompanyScopedCapture:
    """Verified in-memory model candidate; not an accepted portable dataset."""

    model: str
    plan_hash: str
    scope_hash: str
    membership_field: str | None
    records: tuple[OdooCapturedCompanyRecord, ...] = field(repr=False)
    context_row_counts: tuple[int, ...]
    context_digests: tuple[str, ...]
    context_high_water_ids: tuple[int, ...] = field(repr=False)
    response_bytes: int
    normalized_bytes: int
    schema: CompanyCaptureModelSchema = field(repr=False)

    def __post_init__(self) -> None:
        require_hash(self.plan_hash, "company_capture_plan_hash")
        require_hash(self.scope_hash, "company_scope_hash")
        counts = self.context_row_counts
        if not counts:
            raise OdooSourceCaptureConsistencyError(
                "The company capture evidence is incomplete."
            )
        broad_count, *singleton_counts = counts
        expected_observations = (
            sum(singleton_counts) if singleton_counts else broad_count
        )
        ids = tuple(record.record_id for record in self.records)
        if (
            _MODEL.fullmatch(self.model) is None
            or self.schema.model != self.model
            or any(type(count) is not int or count < 0 for count in counts)
            or broad_count != len(ids)
            or ids != tuple(sorted(set(ids)))
            or len(counts) != len(self.context_digests)
            or len(counts) != len(self.context_high_water_ids)
            or sum(len(record.observations) for record in self.records)
            != expected_observations
            or any(
                (count == 0) != (high_water == 0)
                for count, high_water in zip(
                    counts, self.context_high_water_ids, strict=True
                )
            )
            or self.response_bytes <= 0
            or self.normalized_bytes < 0
        ):
            raise OdooSourceCaptureConsistencyError(
                "The company capture evidence is incomplete."
            )
        for digest in self.context_digests:
            require_hash(digest, "company_context_digest")

    @property
    def row_count(self) -> int:
        """Count distinct physical records within this model."""
        return len(self.records)

    @property
    def observation_count(self) -> int:
        """Count bounded rows read in broad and singleton contexts."""
        return sum(self.context_row_counts)

    @property
    def global_membership_complete(self) -> bool:
        """Restricted context reads never establish global company membership."""
        return False
