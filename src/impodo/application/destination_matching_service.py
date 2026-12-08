"""Build bounded, destination-aware matching evidence without Odoo writes."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from math import isfinite
from sys import maxsize
from typing import Any, Protocol, TypeGuard
from uuid import uuid4

from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.transfer_row_inclusion import evaluate_transfer_row_inclusion
from impodo.domain.execution.identity import identity_domain
from impodo.domain.execution.planner import MAX_KEYS_PER_RECORD_REQUEST
from impodo.domain.mapping.contracts import (
    ResolverOrigin,
    RowInclusionMode,
    RowInclusionPolicy,
    ValueMapping,
)
from impodo.domain.mapping.create_field_policy import (
    CreateFieldCoverage,
    VerifiedCreateDefaultAction,
    decide_verified_create_default,
    evaluate_create_field,
    required_create_hook_inputs,
)
from impodo.domain.odoo.compatibility import (
    OdooOperation,
    assess_odoo_operation,
    recognize_odoo_version,
    same_odoo_major,
)
from impodo.domain.odoo.contracts import (
    MetadataRequest,
    MetadataSnapshot,
    RecordRequest,
    RecordSnapshot,
    metadata_snapshot_payload,
    record_snapshot_payload,
)
from impodo.domain.odoo.field_capabilities import (
    is_editable_scalar_field,
    is_editable_scalar_projection,
)
from impodo.domain.odoo.transfer_field_capabilities import (
    is_transferable_relationship_field,
)
from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_restore import OdooRestorePlan, restore_policy_binding
from impodo.domain.odoo_source_policy import (
    CURRENT_ODOO_SOURCE_POLICY,
    odoo_source_policy,
)
from impodo.domain.odoo_source_scope import capture_relationship_role_override
from impodo.domain.serialization import content_hash
from impodo.domain.shared.models import (
    BusinessReference,
    FieldMetadata,
    OdooReadIdentity,
    TargetRecord,
    canonical_json_bytes,
    target_record_binding_hash,
)
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.workspace.business_keys import (
    governed_transfer_identity,
    recommend_business_key,
)
from impodo.domain.workspace.contracts import (
    SchemaField,
    SchemaModel,
    SourceDatasetSet,
    SourceSelection,
)
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationIdentityRowEvidence,
    DestinationIdentityStatus,
    DestinationMatchIdentityEvidence,
    DestinationModelIdentityEvidence,
    protected_matching_origins_hash,
)
from impodo.domain.workspace.destination_matching import (
    DESTINATION_CREATE_ONLY_HANDLINGS,
    DESTINATION_HANDLINGS,
    DESTINATION_HIERARCHY_UPDATE_HANDLING,
    DESTINATION_HIERARCHY_UPDATE_HANDLINGS,
    DESTINATION_HIERARCHY_UPSERT_HANDLING,
    DESTINATION_NO_WRITE_HANDLINGS,
    DestinationCreateFieldDecision,
    DestinationCreateFieldEvidence,
    DestinationCreateFieldEvidenceValue,
    DestinationCreateIncomingReferenceCandidate,
    DestinationCreateReferenceCandidate,
    DestinationMatchPlan,
    DestinationModelMatch,
    DestinationRelationshipMatch,
    resolver_origin_for_destination_handling,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.hierarchical_transfer_identity import (
    HierarchyIdentitySpec,
    HierarchyTransferIdentityError,
    captured_hierarchy_references,
    has_populated_hierarchy_external_scope,
    hierarchy_external_scope_key_problem,
    hierarchy_external_scope_targets,
    hierarchy_identity_schema_problem,
    hierarchy_identity_token,
    hierarchy_record_references,
    is_hierarchy_update_scalar_field,
)
from impodo.domain.workspace.odoo_relationship_compilation import (
    OdooRelationshipCompilationError,
    compile_odoo_relationship_datasets,
)
from impodo.domain.workspace.portable_identity import (
    captured_scope_references,
    direct_scope_creation_problem,
    direct_scoped_integer_key_problem,
    portable_components,
    portable_identity,
    record_identity,
    scoped_identity,
    scoped_integer_components,
    scoped_record_identity,
)
from impodo.domain.workspace.transfer_identity_aliases import (
    DestinationIdentityAliasEvidence,
    DestinationIdentityAliasEvidenceValue,
    TransferIdentityAliasBinding,
    is_composite_identity_alias_field,
    resolve_transfer_identity_aliases,
)
from impodo.domain.workspace.workbench import (
    WorkspaceState,
    transfer_destination_identity_hash,
    transfer_destination_workspace,
)

DESTINATION_MATCH_MAX_DISTINCT_KEYS = CURRENT_ODOO_SOURCE_POLICY.max_rows
DESTINATION_MATCH_RECORD_LIMIT = MAX_KEYS_PER_RECORD_REQUEST + 1
_TEXT_KEY_TYPES = frozenset({"char", "text", "selection"})



class MatchingSourceSchema(Protocol):
    """Read-only, verified source metadata needed by the shared matcher."""

    @property
    def models(self) -> tuple[SchemaModel, ...]: ...

    @property
    def odoo_version(self) -> str: ...

    @property
    def content_hash(self) -> str: ...


def selected_governed_transfer_problems(
    selection: SourceDatasetSet, schema: MatchingSourceSchema,
) -> dict[str, str]:
    """Report each mandatory reviewed identity's capture prerequisites."""

    models = {model.name: model for model in schema.models}
    selected_models = {dataset.source.model for dataset in selection.datasets if isinstance(dataset.source, OdooSourceBinding)}
    problems = {}
    for dataset in selection.datasets:
        model = models.get(dataset.source.model) if isinstance(dataset.source, OdooSourceBinding) else None
        if model is None:
            continue
        policy = governed_transfer_identity(model, odoo_version=schema.odoo_version)
        if policy is None:
            continue
        if policy.problem is not None:
            problems[dataset.dataset_id] = policy.problem
            continue
        captured = {column.source_name for column in dataset.columns}
        required = set(policy.key_fields)
        if policy.comparison_field:
            required.add(policy.comparison_field)
        if not required.issubset(captured):
            labels = ", ".join(field.label for field in model.fields if field.name in required)
            problems[dataset.dataset_id] = f"Capture {labels} and the protected identity relationships for {model.label} before matching."
        elif policy.hierarchy_spec is not None:
            missing = set(policy.hierarchy_spec.scope_models) - selected_models
            if missing:
                labels = ", ".join(models[name].label if name in models else name for name in sorted(missing))
                problems[dataset.dataset_id] = f"Include {labels} as supporting data to review the hierarchy of {model.label}."
    return problems


def selected_governed_transfer_problem(selection: SourceDatasetSet, schema: MatchingSourceSchema) -> str | None:
    """Keep unqualified mandatory identities out of new destination checks."""

    return next(iter(selected_governed_transfer_problems(selection, schema).values()), None)


class DestinationSourceValueReader(Protocol):
    def source_condition_rows(
        self, workspace_id: str, dataset_id: str, source_column_keys: Sequence[str]
    ) -> tuple[tuple[object, ...], ...]: ...

    def source_identity_counts(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_key: str,
        *,
        maximum_distinct_values: int,
    ) -> tuple[tuple[str, int], ...]: ...

    def source_key_rows(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_key: str,
    ) -> tuple[str | None, ...]: ...

    def source_key_tuples(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_keys: Sequence[str],
    ) -> tuple[tuple[str | None, ...], ...]: ...


class DestinationMatchReader(Protocol):
    def __call__(
        self,
        workspace_state: WorkspaceState,
        api_key: str,
        metadata_requests: tuple[MetadataRequest, ...],
        record_requests: tuple[RecordRequest, ...],
        /,
    ) -> tuple[MetadataSnapshot, RecordSnapshot]: ...


class DestinationCreateFieldStore(Protocol):
    """Persist exact protected create-field values behind an opaque port."""

    def put(
        self,
        project_id: str,
        plan: DestinationMatchPlan,
    ) -> DestinationMatchPlan:
        """Protect exact values and return the plan with its artifact binding."""
        ...

    def read(
        self,
        project_id: str,
        plan: DestinationMatchPlan,
    ) -> DestinationCreateFieldEvidence | None:
        """Read exact values only when every plan binding still matches."""
        ...


@dataclass(frozen=True, slots=True)
class DestinationMatchKeyChoice:
    dataset_id: str
    source_column_key: str
    additional_source_column_keys: tuple[str, ...] = ()
    destination_handling: str = "transfer"
    row_inclusion: RowInclusionPolicy = dataclass_field(default_factory=RowInclusionPolicy)
    scope_fields: tuple[str, ...] = ()
    identity_aliases: tuple[ValueMapping, ...] = ()

    def __post_init__(self) -> None:
        if self.destination_handling not in DESTINATION_HANDLINGS:
            raise ValueError("Destination handling is invalid")
        if len(self.scope_fields) > 2 or len(set(self.scope_fields)) != len(self.scope_fields) or any(not name or "." in name for name in self.scope_fields):
            raise ValueError("Choose one parent scope and at most one additional hierarchy scope")

    @property
    def source_column_keys(self) -> tuple[str, ...]:
        return (self.source_column_key, *self.additional_source_column_keys)


@dataclass(frozen=True, slots=True)
class DestinationGovernedIdentityComponent:
    """One required business component shown without making it optional."""

    field_name: str
    label: str
    scope: bool = False


@dataclass(frozen=True, slots=True)
class DestinationGovernedKeyChoice:
    """One model-aware identity that Stage 4 must apply exactly."""

    dataset_id: str
    source_column_keys: tuple[str, ...]
    key_fields: tuple[str, ...]
    title: str
    reason: str
    warning: str
    components: tuple[DestinationGovernedIdentityComponent, ...]
    comparison_label: str
    comparison_field: str
    relationship_scoped: bool = False
    hierarchical_identity: bool = False
    hierarchy_spec: HierarchyIdentitySpec | None = None


@dataclass(frozen=True, slots=True)
class _HierarchyLookupBatch:
    keys: tuple[str, ...]
    domain: tuple[object, ...]


@dataclass(frozen=True, slots=True)
class _PreparedModel:
    dataset_id: str
    dataset_name: str
    model: str
    model_label: str
    source_column_key: str
    source_column_keys: tuple[str, ...]
    key_field: str
    key_fields: tuple[str, ...]
    key_field_label: str
    source_row_count: int
    source_counts: Counter[str]
    source_query_values: tuple[tuple[bool | int | float | str, ...], ...]
    source_identity_values: tuple[tuple[bool | int | float | str, ...], ...]
    source_fields: tuple[SchemaField, ...]
    destination_managed_fields: tuple[str, ...]
    identity_source_rows: tuple[tuple[str | None, ...], ...] | None = dataclass_field(default=None, repr=False)
    direct_integer_rows: tuple[tuple[int, ...], ...] | None = dataclass_field(default=None, repr=False)
    minimum_identity_fields: tuple[str, ...] = ()
    minimum_identity_relationship_fields: tuple[str, ...] = ()
    excluded_source_row_numbers: tuple[int, ...] = ()
    unreferenced_source_row_numbers: tuple[int, ...] = ()
    destination_handling: str = "transfer"
    row_inclusion: RowInclusionPolicy = dataclass_field(default_factory=RowInclusionPolicy)
    rule_excluded_source_row_numbers: tuple[int, ...] = ()
    rule_blocked_source_row_numbers: tuple[int, ...] = ()
    restore_plan: OdooRestorePlan | None = None
    scope_fields: tuple[str, ...] = ()
    scope_dataset_ids: tuple[str, ...] = ()
    source_scope_values: tuple[tuple[BusinessReference, ...], ...] = ()
    destination_scope_references: Mapping[int, BusinessReference] = dataclass_field(default_factory=dict)
    source_query_keys: tuple[str, ...] = ()
    identity_aliases: tuple[ValueMapping, ...] = ()
    composite_alias_key_types: tuple[str, ...] = ()
    identity_alias_binding: TransferIdentityAliasBinding | None = None
    destination_identity_by_source: Mapping[str, tuple[str, ...]] = dataclass_field(default_factory=dict)
    source_token_by_destination: Mapping[str, str] = dataclass_field(default_factory=dict)
    hierarchy_source_tokens: tuple[str, ...] = ()
    hierarchy_target_references: Mapping[int, BusinessReference] = dataclass_field(default_factory=dict)
    hierarchy_request_batches: tuple[_HierarchyLookupBatch, ...] = ()
    hierarchy_spec: HierarchyIdentitySpec | None = None
    hierarchy_key_types: tuple[str, ...] = ()
    hierarchy_external_scope_allowed: bool = False
    hierarchy_external_key_fields: tuple[str, ...] = ()
    hierarchy_external_key_types: tuple[str, ...] = ()
    hierarchy_external_references: tuple[BusinessReference, ...] = ()

    @property
    def hierarchical_identity(self) -> bool:
        return self.hierarchy_spec is not None

    @property
    def included_source_row_count(self) -> int:
        return self.source_row_count - len(self.omitted_source_row_numbers)

    @property
    def omitted_source_row_numbers(self) -> tuple[int, ...]:
        return tuple(
            sorted(
                set(self.excluded_source_row_numbers)
                | set(self.unreferenced_source_row_numbers)
                | set(self.rule_excluded_source_row_numbers)
                | set(self.rule_blocked_source_row_numbers)
            )
        )


@dataclass(frozen=True, slots=True)
class _PreparedRelationship:
    owner: _PreparedModel
    field: SchemaField
    related: _PreparedModel
    inverse_field: str | None


def _prepared_record_identity(item: _PreparedModel, row: TargetRecord) -> str:
    """Translate a target lookup key back to its unchanged source classification."""

    if item.hierarchy_spec is not None:
        reference = item.hierarchy_target_references.get(row.odoo_id)
        if reference is None:
            raise WorkspaceError("The destination hierarchy evidence is incomplete")
        return hierarchy_identity_token(
            item.hierarchy_spec, reference, external_key_fields=item.hierarchy_external_key_fields,
        )
    key = scoped_record_identity(
        row.values, item.key_fields, item.scope_fields, item.destination_scope_references,
        integer_key=item.direct_integer_rows is not None,
    )
    return item.source_token_by_destination.get(key, "") if item.identity_aliases else key


def _identity_row_evidence(
    ordinal: int,
    token: str,
    omitted: bool,
    source_counts: Mapping[str, int],
    destination_counts: Mapping[str, int],
    identity_targets: Mapping[str, int],
    destination_unresolved: bool,
) -> DestinationIdentityRowEvidence:
    """Select a target only when both sides have one complete reviewed match."""
    if omitted:
        return DestinationIdentityRowEvidence(ordinal, DestinationIdentityStatus.OMITTED, "", None)
    if not token:
        return DestinationIdentityRowEvidence(ordinal, DestinationIdentityStatus.SOURCE_BLANK, "", None)
    if source_counts[token] != 1:
        status = DestinationIdentityStatus.SOURCE_DUPLICATE
    elif destination_unresolved:
        status = DestinationIdentityStatus.TARGET_UNRESOLVED
    elif destination_counts.get(token, 0) > 1:
        status = DestinationIdentityStatus.TARGET_AMBIGUOUS
    elif not destination_counts.get(token, 0):
        status = DestinationIdentityStatus.TARGET_MISSING
    else:
        return DestinationIdentityRowEvidence(
            ordinal, DestinationIdentityStatus.TARGET_UNIQUE, token, identity_targets[token],
        )
    return DestinationIdentityRowEvidence(ordinal, status, token, None)


def _protected_identity_read_unresolved(
    item: _PreparedModel,
    result: DestinationModelMatch,
    source: SchemaModel,
    metadata: MetadataSnapshot,
    records: RecordSnapshot,
) -> bool:
    """Do not select protected IDs from incomplete key or scope evidence."""
    if not item.source_counts:
        return False
    destination = metadata.models.get(item.model)
    required = set(item.key_fields) | set(item.scope_fields)
    source_fields = {field.name: field for field in source.fields}
    return (
        result.destination_limit_reached
        or destination is None
        or not required.issubset(records.requested_fields.get(item.model, ()))
        or item.model not in records.records
        or any(
            (target := destination.fields.get(name)) is None
            or target.type != source_fields[name].type
            or target.relation != source_fields[name].relation
            for name in required
        )
        or any(
            record.model != item.model or not required.issubset(record.values)
            for record in records.records[item.model]
        )
    )


_ODOO_DESTINATION_MANAGED_SCALAR_FIELDS = frozenset({"parent_path"})


def _closed_implicit_leaf_relationships(
    models: Mapping[str, SchemaModel],
    scope: OdooRelationshipScope | None,
) -> frozenset[tuple[str, str]]:
    """Do not invent provenance for graph edges intentionally closed at capture.

    Reviewed projections with an explicit decision for an edge remain the
    authority for that edge. Old rootless scopes cannot prove a linked-only
    role, so they retain the existing protected-evidence checks.
    """

    if scope is None or not scope.root_models:
        return frozenset()
    references = scope.reference_models
    minimum_create = scope.create_if_missing_models
    roots = frozenset(scope.root_models)
    closed: set[tuple[str, str]] = set()
    for name in sorted((references | minimum_create) - roots):
        model = models.get(name)
        if model is None:
            continue
        identity = recommend_business_key(model)
        identity_scope = frozenset(identity.scope_fields if identity else ())
        closed.update(
            (name, field.name)
            for field in model.fields
            if field.relation is not None
            and capture_relationship_role_override(
                field,
                linked_only=True,
                reference_only=name in references,
                leaf=True,
                minimum_create_leaf=name in minimum_create,
                identity_scope=field.name in identity_scope,
            ) is False
        )
    return frozenset(closed)


def _reviewed_relationship(
    model: str,
    field: SchemaField,
    models: Mapping[str, SchemaModel],
    decisions: Mapping[tuple[str, str], OdooRelationshipScopeDecision] | None,
    implicit_leaf_exclusions: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[bool, str | None]:
    """Respect saved direct decisions and reviewed inverse child capture edges."""
    related = models.get(field.relation or "")
    inverse_fields = tuple(sorted(
        candidate.name for candidate in (related.fields if related is not None else ())
        if field.type == "many2one" and candidate.type == "one2many"
        and candidate.relation == model and candidate.relation_field == field.name
    ))
    inverse = inverse_fields[0] if inverse_fields else None
    if decisions is None:
        return True, inverse
    admitted = {
        OdooRelationshipCaptureAction.CAPTURE_LINKED,
        OdooRelationshipCaptureAction.MATCH_EXISTING,
        OdooRelationshipCaptureAction.PRESERVE_LINKED,
    }
    direct = decisions.get((model, field.name))
    if direct is not None:
        if direct.relation_model != field.relation:
            raise WorkspaceError(f"The saved source relationship model changed for {model}.{field.name}")
        return direct.action in admitted, inverse
    if (model, field.name) in implicit_leaf_exclusions:
        return False, None
    if field.relation == model:
        # Captured self-parent closure is implicit; an explicit exclusion wins.
        return True, inverse
    for name in inverse_fields:
        saved = decisions.get((field.relation or "", name))
        if saved is not None and saved.action in admitted and saved.relation_model == model:
            return True, name
    return False, None


def _is_transferable_scalar_field(
    field: SchemaField,
    selected_source_names: set[str],
) -> bool:
    """Keep captured business values while excluding Odoo-managed evidence."""

    return (
        field.name in selected_source_names
        and field.name not in _ODOO_DESTINATION_MANAGED_SCALAR_FIELDS
        and field.type not in {"many2one", "many2many", "one2many"}
        and not field.readonly
        and field.related is not True
        and (
            (
                field.stored is not False
                and (
                    field.stored is True
                    or field.computed is not True
                    or field.has_inverse is True
                )
            )
            or is_editable_scalar_projection(field)
        )
    )


def _is_destination_managed_scalar_field(
    field: SchemaField,
    selected_source_names: set[str],
) -> bool:
    """Identify captured framework values that destination Odoo must rebuild."""

    return bool(
        field.name in selected_source_names
        and field.type not in {"many2one", "many2many", "one2many"}
        and (
            field.name in _ODOO_DESTINATION_MANAGED_SCALAR_FIELDS
            or field.related is True
        )
    )


def _destination_record_requests(
    prepared: tuple[_PreparedModel, ...],
) -> tuple[RecordRequest, ...]:
    """Plan exact business-key reads in the shared bounded key size."""

    requests: list[RecordRequest] = []
    for item in sorted(prepared, key=lambda current: current.model):
        if item.hierarchical_identity:
            requests.extend(_hierarchy_record_requests(item))
            continue
        values = item.source_query_values
        policy_fields = (
            tuple(field.destination.name for field in item.restore_plan.fields)
            if item.restore_plan is not None
            else ()
        )
        for start in range(0, len(values), MAX_KEYS_PER_RECORD_REQUEST):
            batch = values[start : start + MAX_KEYS_PER_RECORD_REQUEST]
            requests.append(
                RecordRequest(
                    model=item.model,
                    fields=tuple(sorted(set(item.key_fields) | set(item.scope_fields) | set(policy_fields))) if policy_fields or item.scope_fields else item.key_fields,
                    domain=_exact_identity_domain((*item.key_fields, *item.scope_fields), batch),
                    limit=DESTINATION_MATCH_RECORD_LIMIT,
                )
            )
    return tuple(requests)


def _hierarchy_record_requests(item: _PreparedModel) -> tuple[RecordRequest, ...]:
    """Search exact keys and ancestor scopes in bounded groups."""
    return tuple(
        RecordRequest(
            model=item.model,
            fields=(*item.key_fields, *item.scope_fields),
            domain=batch.domain,
            limit=DESTINATION_MATCH_RECORD_LIMIT,
        ) for batch in item.hierarchy_request_batches
    )


def _hierarchy_lookup_batches(
    spec: HierarchyIdentitySpec,
    references: tuple[BusinessReference, ...], tokens: tuple[str, ...],
    *, odoo_major: int,
) -> tuple[_HierarchyLookupBatch, ...]:
    """Bound groups by encoded request bytes and retain their sentinel membership."""

    # Reserve the known search_read envelope, including a full pagination
    # offset. The connector additionally accounts for its exact target context
    # and may split positive OR groups while retaining each original cap.
    envelope_size = len(canonical_json_bytes({
        "domain": (), "fields": ("id", *spec.key_fields, *spec.scope_fields),
        "offset": maxsize, "limit": DESTINATION_MATCH_RECORD_LIMIT,
        "order": "id asc", "context": {},
    })) - 2
    policy = odoo_source_policy(odoo_major)
    if policy is None:
        raise WorkspaceError("The source policy is unavailable for this hierarchy check")
    maximum_domain_bytes = policy.max_request_bytes - envelope_size
    by_key = dict(zip(tokens, references, strict=True))
    batches: list[_HierarchyLookupBatch] = []
    keys: list[str] = []
    expressions: list[object] = []
    domain_size = 2  # Empty JSON array.
    for key in sorted(by_key):
        reference = by_key[key]
        terms = identity_domain(reference.target_fields, reference.key, reference.target_scope_fields, reference.scope)
        expression = tuple(["&"] * (len(terms) - 1)) + tuple((field, operator, False if value is None else value) for field, operator, value in terms)
        expression_size = len(canonical_json_bytes(expression)) - 2
        if expression_size + 2 > maximum_domain_bytes:
            raise WorkspaceError("A hierarchy identity exceeds the safe Odoo lookup request size. Review its parent path before matching.")
        # Every additional expression adds one encoded OR operator and two
        # array separators, besides the expression's own elements.
        added_size = expression_size + (5 if keys else 0)
        if keys and (len(keys) == MAX_KEYS_PER_RECORD_REQUEST or domain_size + added_size > maximum_domain_bytes):
            batches.append(_HierarchyLookupBatch(tuple(keys), tuple(["|"] * (len(keys) - 1) + expressions)))
            keys, expressions, domain_size = [], [], 2
            added_size = expression_size
        keys.append(key)
        expressions.extend(expression)
        domain_size += added_size
    if keys:
        batches.append(_HierarchyLookupBatch(tuple(keys), tuple(["|"] * (len(keys) - 1) + expressions)))
    return tuple(batches)


def _exact_identity_domain(
    fields: tuple[str, ...],
    values: Sequence[tuple[bool | int | float | str, ...]],
) -> tuple[object, ...]:
    """Return one exact Odoo domain for at most one governed key chunk."""

    if not fields or not values or any(len(value) != len(fields) for value in values):
        raise WorkspaceError("Destination matching key evidence is incomplete")
    if len(fields) == 1:
        return ((fields[0], "in", tuple(value[0] for value in values)),)
    expressions: list[list[object]] = []
    for value in values:
        terms: list[object] = [
            (field, "=", component)
            for field, component in zip(fields, value, strict=True)
        ]
        expressions.append(["&"] * (len(terms) - 1) + terms)
    return tuple(
        ["|"] * (len(expressions) - 1)
        + [term for expression in expressions for term in expression]
    )


def _destination_chunk_limit_reached(
    item: _PreparedModel,
    target_rows: Sequence[TargetRecord],
) -> bool:
    """Detect a truncated exact-key chunk without exposing its key values."""

    chunk_by_key = (
        {key: index for index, batch in enumerate(item.hierarchy_request_batches) for key in batch.keys}
        if item.hierarchical_identity else {
            key: index // MAX_KEYS_PER_RECORD_REQUEST
            for index, key in enumerate(item.source_query_keys or tuple(portable_identity(identity) for identity in item.source_query_values))
        }
    )
    counts: Counter[int] = Counter()
    for row in target_rows:
        value = _prepared_record_identity(item, row)
        chunk = chunk_by_key.get(value)
        if chunk is not None:
            counts[chunk] += 1
    return any(count >= DESTINATION_MATCH_RECORD_LIMIT for count in counts.values())


def _matching_snapshot_hashes(payload: dict[str, Any], *, semantic: bool) -> tuple[str, str]:
    """Hash raw audit evidence and, when requested, all facts except capture time."""
    snapshot_hash = content_hash(payload)
    if not semantic:
        return snapshot_hash, ""
    del payload["fingerprint"]["snapshot_timestamp"]
    return snapshot_hash, content_hash(payload)


class DestinationMatchingService:
    """Check same-name destination fields and exact natural-key matches."""

    def __init__(
        self, source_values: DestinationSourceValueReader, *,
        local_operation: LocalOperation = direct_local_operation,
    ) -> None:
        self._source_values = source_values
        self._run_local = local_operation

    def check(
        self,
        workspace: WorkspaceState,
        selection: SourceSelection,
        source_schema: MatchingSourceSchema,
        choices: Sequence[DestinationMatchKeyChoice],
        *,
        api_key: str,
        credential_binding_hash: str,
        read_identity: OdooReadIdentity,
        reader: DestinationMatchReader,
        recorded_by: str,
        source_origins: Mapping[str, tuple[OdooOriginBatch, ...]] | None = None,
        excluded_source_rows: Mapping[str, Sequence[int]] | None = None,
        relationship_scope: OdooRelationshipScope | None = None,
        row_inclusion_confirmation_hash: str | None = None,
        restore_plans: Mapping[str, OdooRestorePlan] | None = None,
        record_snapshot_sink: Callable[[RecordSnapshot], None] | None = None,
        identity_evidence_sink: Callable[[DestinationMatchIdentityEvidence], None] | None = None,
        semantic_snapshot_sink: Callable[[tuple[str, str]], None] | None = None,
        allow_hierarchy_updates: bool = False,
        allow_composite_identity_aliases: bool = False,
        allow_populated_hierarchy_scope: bool = False,
        allow_scoped_integer_keys: bool = False,
        allow_incoming_direct_scope: bool = False,
    ) -> DestinationMatchPlan:
        """Return a current plan from one bounded metadata/record read.

        The optional protected identity sink receives complete row decisions
        only after the normal plan and relationship validations succeed. Its
        transient data must not be published as ordinary match evidence.
        Composite reference aliases require the ordinary or saved workflow's
        explicit capability; grouped matching remains outside that extension.
        """

        if not workspace.destination_verified:
            raise WorkspaceError("Verify the destination Odoo connection first")
        if identity_evidence_sink is not None:
            # Copy only the narrow mapping; typed pages are immutable. The
            # digest must describe the same origin input used throughout this
            # matching check, even if a caller later changes its dictionary.
            source_origins = dict(source_origins or {})
        destination_binding_hash = ""
        if identity_evidence_sink is not None:
            binding = workspace.destination_database_binding
            if binding is None:
                raise WorkspaceError("Review the current destination database before checking protected identities")
            destination_binding_hash = binding.content_hash
        identity_problem = selected_governed_transfer_problem(selection, source_schema)
        if identity_problem is not None:
            raise WorkspaceError(identity_problem)
        try:
            restore_policy_binding(restore_plans, workspace.saved_restore_generation_id)
        except ValueError as error:
            raise WorkspaceError(str(error)) from error
        selected = {item.dataset_id: item.source_column_keys for item in choices}
        destination_handlings = {
            item.dataset_id: item.destination_handling for item in choices
        }
        row_policies = {item.dataset_id: item.row_inclusion for item in choices}
        chosen_scopes = {item.dataset_id: item.scope_fields for item in choices}
        chosen_aliases = {item.dataset_id: item.identity_aliases for item in choices}
        scope_candidates = destination_match_scope_candidates(selection, source_schema, relationship_scope)
        if len(selected) != len(choices):
            raise WorkspaceError("Choose one matching field for each source table")
        if set(selected) != {item.dataset_id for item in selection.datasets}:
            raise WorkspaceError("Choose one matching field for each source table")

        source_models = {item.name: item for item in source_schema.models}
        reviewed_decisions = (
            {item.identity: item for item in relationship_scope.decisions}
            if relationship_scope is not None else None
        )
        implicit_leaf_exclusions = _closed_implicit_leaf_relationships(
            source_models, relationship_scope,
        )
        governed_choices = destination_governed_key_choices(
            selection,
            source_schema,
        )
        selected_model_names = {
            dataset.source.model
            for dataset in selection.datasets
            if isinstance(dataset.source, OdooSourceBinding)
        }
        datasets_by_model = {dataset.source.model: dataset for dataset in selection.datasets if isinstance(dataset.source, OdooSourceBinding)}
        # Retain exact provider rows from the first frozen read whenever a
        # later scope crosswalk needs the complete source order.
        identity_provider_ids: set[str] = set()
        ordinary_external_scope = (
            allow_populated_hierarchy_scope and restore_plans is None
            and workspace.saved_restore_generation_id is None
        )
        saved_reference_external_scope = (
            allow_populated_hierarchy_scope and restore_plans is not None
            and workspace.saved_restore_generation_id is not None
        )
        saved_reference_scope_ids: set[str] = set()
        if ordinary_external_scope or saved_reference_external_scope:
            for dataset in selection.datasets:
                scope = chosen_scopes[dataset.dataset_id]
                if len(scope) != 2 or dataset.dataset_id in governed_choices:
                    continue
                if not any(
                    members for batch in (source_origins or {}).get(dataset.dataset_id, ())
                    for column in batch.relationships if column.field_name == scope[1]
                    for members in column.values
                ):
                    continue
                if not isinstance(dataset.source, OdooSourceBinding):
                    continue
                source_model = source_models.get(dataset.source.model)
                if source_model is None:
                    continue
                provider_field = next((field for field in source_model.fields if field.name == scope[1]), None)
                provider = datasets_by_model.get(provider_field.relation or "") if provider_field is not None else None
                if provider is not None:
                    if saved_reference_external_scope:
                        # A saved restore may use a populated external scope
                        # only as immutable reference evidence. Neither the
                        # hierarchy nor its provider may have a restore plan.
                        if (
                            destination_handlings[dataset.dataset_id] != "reference_only"
                            or destination_handlings[provider.dataset_id] != "reference_only"
                            or dataset.source.model in (restore_plans or {})
                            or provider_field is None
                            or provider_field.relation in (restore_plans or {})
                        ):
                            continue
                        saved_reference_scope_ids.add(dataset.dataset_id)
                    identity_provider_ids.add(provider.dataset_id)
        if allow_scoped_integer_keys or allow_incoming_direct_scope:
            for dataset in selection.datasets:
                scope = chosen_scopes[dataset.dataset_id]
                key_columns = selected[dataset.dataset_id]
                if len(scope) != 1 or len(key_columns) != 1 or not isinstance(dataset.source, OdooSourceBinding):
                    continue
                model = source_models.get(dataset.source.model)
                key_name = next((column.source_name for column in dataset.columns if column.stable_key == key_columns[0]), None)
                if model is None or not any(
                    field.name == key_name and (
                        field.type == "integer" or (
                            allow_incoming_direct_scope and field.type in _TEXT_KEY_TYPES
                        )
                    ) for field in model.fields
                ):
                    continue
                provider_field = next((field for field in model.fields if field.name == scope[0]), None)
                if provider_field is None or provider_field.relation == model.name:
                    continue
                provider = datasets_by_model.get(provider_field.relation or "")
                if provider is not None:
                    identity_provider_ids.add(provider.dataset_id)
                    # Direct owners also need their complete row order.
                    # Integer owners already use one typed raw projection.
                    if allow_incoming_direct_scope:
                        identity_provider_ids.add(dataset.dataset_id)
        if restore_plans is not None and set(restore_plans) - selected_model_names:
            raise WorkspaceError("Restore field plans contain an unselected record type")
        try:
            restore_policy_binding(
                restore_plans, workspace.saved_restore_generation_id,
                required_models=(dataset.source.model for dataset in selection.datasets if isinstance(dataset.source, OdooSourceBinding) and destination_handlings[dataset.dataset_id] not in DESTINATION_NO_WRITE_HANDLINGS),
            )
        except ValueError as error:
            raise WorkspaceError(str(error)) from error
        def prepare():
            """Build the local projection and release owners before Odoo reads."""
            prepared: list[_PreparedModel] = []
            exclusions_by_dataset = dict(excluded_source_rows or {})
            if set(exclusions_by_dataset) - {
                item.dataset_id for item in selection.datasets
            }:
                raise WorkspaceError("Excluded source rows do not belong to this selection")
            for dataset in selection.datasets:
                if not isinstance(dataset.source, OdooSourceBinding):
                    raise WorkspaceError(
                        "Destination matching currently requires frozen Odoo source tables"
                    )
                source_model = source_models.get(dataset.source.model)
                if source_model is None:
                    raise WorkspaceError(
                        f"Refresh the source fields for {dataset.source.model} first"
                    )
                restore_plan = (restore_plans or {}).get(source_model.name)
                restore_source_fields = (
                    {field.source.name for field in restore_plan.fields}
                    if restore_plan is not None else None
                )
                if restore_plan is not None and (
                    not same_odoo_major(restore_plan.source_version, source_schema.odoo_version)
                    or any(field.source not in source_model.fields for field in restore_plan.fields)
                ):
                    raise WorkspaceError("The restore policies no longer describe the saved source fields")
                source_column_keys = selected[dataset.dataset_id]
                governed = governed_choices.get(dataset.dataset_id)
                recommended_identity = recommend_business_key(source_model)
                if (
                    governed is not None
                    and source_column_keys != governed.source_column_keys
                ):
                    raise WorkspaceError(
                        f"{source_model.label} uses the governed identity "
                        f"{governed.title}; reload this page and try again"
                    )
                if not 1 <= len(source_column_keys) <= 3 or len(
                    set(source_column_keys)
                ) != len(source_column_keys):
                    raise WorkspaceError(
                        f"Choose one to three distinct matching fields for {dataset.name}"
                    )
                columns_by_key = {item.stable_key: item for item in dataset.columns}
                source_columns = tuple(
                    column
                    for key in source_column_keys
                    if (column := columns_by_key.get(key)) is not None
                )
                if len(source_columns) != len(source_column_keys):
                    raise WorkspaceError(
                        f"Choose a current matching field for {dataset.name}"
                    )
                fields_by_name = {item.name: item for item in source_model.fields}
                key_fields = tuple(
                    field
                    for column in source_columns
                    if (field := fields_by_name.get(column.source_name)) is not None
                )
                if (
                    not key_fields
                    or len(key_fields) != len(source_columns)
                    or any(
                        field.type not in _TEXT_KEY_TYPES | {"integer"}
                        for field in key_fields
                    )
                ):
                    raise WorkspaceError(
                        f"Choose a text first matching field and scalar components for {dataset.name}"
                    )
                key_field = key_fields[0]
                composite_alias = len(key_fields) > 1 and bool(chosen_aliases[dataset.dataset_id])
                if composite_alias:
                    if not allow_composite_identity_aliases:
                        raise WorkspaceError("Composite reference mappings require an ordinary or saved transfer workflow.")
                    if not all(is_composite_identity_alias_field(field) for field in key_fields):
                        raise WorkspaceError("Composite reference mappings need verified stored, searchable text or selection key fields.")
                hierarchy_spec = governed.hierarchy_spec if governed is not None else None
                selected_scopes = chosen_scopes[dataset.dataset_id]
                if hierarchy_spec is not None:
                    if selected_scopes not in ((), hierarchy_spec.scope_fields):
                        raise WorkspaceError(f"Keep the required hierarchy identity for {source_model.label}")
                    if relationship_scope is not None:
                        decisions = {decision.identity: decision for decision in relationship_scope.decisions}
                        for field_name, scope_model in zip(hierarchy_spec.scope_fields, hierarchy_spec.scope_models, strict=True):
                            decision = decisions.get((source_model.name, field_name))
                            if decision is not None and (decision.relation_model != scope_model or decision.action not in {
                                OdooRelationshipCaptureAction.CAPTURE_LINKED,
                                OdooRelationshipCaptureAction.MATCH_EXISTING,
                                OdooRelationshipCaptureAction.PRESERVE_LINKED,
                            }):
                                raise WorkspaceError(f"Review the required hierarchy relationship {fields_by_name[field_name].label} for {source_model.label} in Source data")
                    selected_scopes = hierarchy_spec.scope_fields
                elif selected_scopes and (parent_field := fields_by_name.get(selected_scopes[0])) is not None and parent_field.relation == source_model.name:
                    if governed is not None:
                        raise WorkspaceError(f"Keep the required identity for {source_model.label}")
                    if not set(selected_scopes).issubset(name for name, _ in scope_candidates.get(dataset.dataset_id, ())):
                        raise WorkspaceError(f"Choose captured and reviewed hierarchy relationships for {source_model.label}")
                    related_fields = tuple(fields_by_name[name] for name in selected_scopes)
                    try:
                        hierarchy_spec = HierarchyIdentitySpec(
                            source_model.name, tuple(field.name for field in key_fields),
                            selected_scopes, tuple(field.relation or "" for field in related_fields),
                        )
                    except ValueError as error:
                        raise WorkspaceError(str(error)) from error
                direct_integer = hierarchy_spec is None and key_field.type == "integer"
                if direct_integer:
                    if (
                        not allow_scoped_integer_keys or len(key_fields) != 1
                        or len(selected_scopes) != 1 or chosen_aliases[dataset.dataset_id]
                        or identity_evidence_sink is not None
                        or destination_handlings[dataset.dataset_id] == "reference_only"
                    ):
                        raise WorkspaceError(f"Choose a text first matching field for {dataset.name}, or one verified integer within an existing direct parent")
                    scope_field = fields_by_name.get(selected_scopes[0])
                    problem = direct_scoped_integer_key_problem(
                        key_field, scope_field, scope_field.relation or "" if scope_field is not None else "",
                    )
                    if problem is not None:
                        raise WorkspaceError(f"{dataset.name}: {problem}")
                    if restore_plans is not None:
                        parent = datasets_by_model.get(scope_field.relation or "") if scope_field is not None else None
                        if (
                            restore_plan is None
                            or destination_handlings[dataset.dataset_id] != "transfer"
                            or parent is None
                            or chosen_scopes[parent.dataset_id]
                            or chosen_aliases[parent.dataset_id]
                            or destination_handlings[parent.dataset_id] not in DESTINATION_NO_WRITE_HANDLINGS
                            or scope_field is None
                            or scope_field.relation in restore_plans
                        ):
                            raise WorkspaceError("Restoring a scoped integer record requires an unscoped existing-only parent without identity aliases")
                elif hierarchy_spec is None and key_field.type not in _TEXT_KEY_TYPES:
                    raise WorkspaceError(f"Choose a text first matching field for {dataset.name}")
                if hierarchy_spec is None and governed is not None and selected_scopes:
                    raise WorkspaceError(f"Keep the required identity for {source_model.label}")
                hierarchy_dataset_ids: tuple[str, ...] = ()
                if hierarchy_spec is not None:
                    shape_problem = hierarchy_identity_schema_problem(hierarchy_spec, source_model.fields)
                    if shape_problem is not None:
                        raise WorkspaceError(f"{source_model.label}: {shape_problem}")
                    if any(name not in datasets_by_model for name in hierarchy_spec.scope_models):
                        raise WorkspaceError(f"Include the reviewed hierarchy scope records for {source_model.label}")
                    hierarchy_datasets = tuple(datasets_by_model[name] for name in hierarchy_spec.scope_models)
                    if any(destination_handlings[item.dataset_id] not in DESTINATION_NO_WRITE_HANDLINGS for item in hierarchy_datasets[1:]):
                        raise WorkspaceError(f"The additional hierarchy scope for {source_model.label} must use existing destination records")
                    handling = destination_handlings[dataset.dataset_id]
                    if (
                        workspace.saved_restore_generation_id is not None
                        and handling not in DESTINATION_NO_WRITE_HANDLINGS
                    ):
                        raise WorkspaceError(
                            "Saved restore hierarchy records must use the reviewed existing-only policy."
                        )
                    if handling in DESTINATION_HIERARCHY_UPDATE_HANDLINGS:
                        if not allow_hierarchy_updates or restore_plans is not None or workspace.saved_restore_generation_id is not None:
                            raise WorkspaceError("Hierarchy updates require an ordinary transfer.")
                    elif handling not in DESTINATION_NO_WRITE_HANDLINGS | DESTINATION_CREATE_ONLY_HANDLINGS:
                        raise WorkspaceError(
                            f"Choose the hierarchy policy explicitly for {source_model.label}. "
                            "Existing hierarchy records must stay unchanged without the update policy."
                        )
                    if row_policies[dataset.dataset_id].mode is not RowInclusionMode.ALL_ROWS:
                        raise WorkspaceError(f"Keep every captured record and parent in the hierarchy of {source_model.label}")
                    hierarchy_dataset_ids = tuple(item.dataset_id for item in hierarchy_datasets)
                    chosen_scopes[dataset.dataset_id] = selected_scopes
                if hierarchy_spec is None and destination_handlings[dataset.dataset_id] in DESTINATION_HIERARCHY_UPDATE_HANDLINGS:
                    raise WorkspaceError("Choose a reviewed hierarchy identity before allowing hierarchy updates.")
                if (
                    governed is None
                    and recommended_identity is not None
                    and recommended_identity.scope_fields
                    and not chosen_scopes[dataset.dataset_id]
                    and tuple(field.name for field in key_fields)
                    == recommended_identity.key_fields
                ):
                    scope = ", ".join(recommended_identity.scope_fields)
                    raise WorkspaceError(
                        f"{source_model.label} requires a relationship-scoped "
                        f"destination identity using {scope}. Impodo cannot yet "
                        "prove that portable scoped match; choose a supported "
                        "identity before creating or reusing destination records."
                    )
                if restore_plan is not None:
                    restored_keys = {field.source.name: field for field in restore_plan.fields}
                    if any(
                        field.name not in restored_keys
                        or restored_keys[field.name].destination.name != field.name
                        for field in key_fields
                    ):
                        raise WorkspaceError("Restore field mappings cannot change the selected matching identity")
                source_counts: Counter[str] = Counter()
                identity_by_key: dict[str, tuple[bool | int | float | str, ...]] = {}
                identity_source_rows: tuple[tuple[str | None, ...], ...] | None = None
                direct_integer_rows: tuple[tuple[int, ...], ...] | None = None
                raw_exclusions = exclusions_by_dataset.get(dataset.dataset_id, ())
                if any(
                    not isinstance(number, int)
                    or isinstance(number, bool)
                    or number < 1
                    or number > dataset.row_count
                    for number in raw_exclusions
                ):
                    raise WorkspaceError(
                        f"Choose current source records for {dataset.name}"
                    )
                exclusions = tuple(sorted(set(raw_exclusions)))
                if exclusions and chosen_scopes[dataset.dataset_id]:
                    raise WorkspaceError("Putting scoped matching issues aside is not yet supported; clear those choices and correct the source or matching scope")
                policy = row_policies[dataset.dataset_id]
                rule_excluded, rule_blocked = evaluate_transfer_row_inclusion(
                    self._source_values, workspace.workspace_id, dataset, policy
                )
                rule_omissions = set(rule_excluded) | set(rule_blocked)
                if direct_integer:
                    # Preserve the actual frozen type; legacy normalized identity
                    # projections intentionally turn scalar keys into strings.
                    raw_rows = self._source_values.source_condition_rows(
                        workspace.workspace_id, dataset.dataset_id, source_column_keys,
                    )
                    if len(raw_rows) != dataset.row_count:
                        raise WorkspaceError(f"The frozen matching rows for {dataset.name} are inconsistent")
                    direct_integer_rows = tuple(scoped_integer_components(row) for row in raw_rows)
                elif hierarchy_spec is not None:
                    # The protected parent/Company origins establish the identity
                    # after every captured hierarchy record has been retained.
                    pass
                elif exclusions or rule_omissions:
                    rows = self._source_values.source_key_tuples(
                        workspace.workspace_id,
                        dataset.dataset_id,
                        source_column_keys,
                    )
                    if len(rows) != dataset.row_count or any(
                        len(row) != len(key_fields) for row in rows
                    ):
                        raise WorkspaceError(
                            f"The frozen matching rows for {dataset.name} are inconsistent"
                        )
                    if identity_evidence_sink is not None or composite_alias or dataset.dataset_id in identity_provider_ids:
                        identity_source_rows = rows
                    full_keys = tuple(portable_identity(row) for row in rows)
                    full_counts = Counter(value for value in full_keys if value)
                    issue_rows = {
                        index
                        for index, value in enumerate(full_keys, start=1)
                        if not value or full_counts[value] > 1
                    }
                    if not set(exclusions).issubset(issue_rows):
                        raise WorkspaceError(
                            f"Only current identity issues can be put aside for {dataset.name}"
                        )
                    for index, row in enumerate(rows, start=1):
                        if index in exclusions or index in rule_omissions:
                            continue
                        value = full_keys[index - 1]
                        if value:
                            source_counts[value] += 1
                            identity = portable_components(row)
                            if len(identity) == len(key_fields):
                                identity_by_key[value] = identity
                elif len(key_fields) == 1 and identity_evidence_sink is None and dataset.dataset_id not in identity_provider_ids:
                    raw_choices = self._source_values.source_identity_counts(
                        workspace.workspace_id,
                        dataset.dataset_id,
                        source_column_keys[0],
                        maximum_distinct_values=DESTINATION_MATCH_MAX_DISTINCT_KEYS,
                    )
                    for raw_value, count in raw_choices:
                        value = portable_identity((raw_value,))
                        if (
                            not value
                            or not isinstance(count, int)
                            or isinstance(count, bool)
                            or count <= 0
                        ):
                            raise WorkspaceError(
                                f"The frozen matching values for {dataset.name} are invalid"
                            )
                        source_counts[value] += count
                        identity = portable_components((raw_value,))
                        if len(identity) == 1:
                            identity_by_key[value] = identity
                else:
                    # Protected evidence needs the exact source order. Derive
                    # its counts and row tokens from one authoritative read
                    # instead of rescanning the frozen snapshot after transport.
                    rows = self._source_values.source_key_tuples(
                        workspace.workspace_id,
                        dataset.dataset_id,
                        source_column_keys,
                    )
                    if len(rows) != dataset.row_count:
                        raise WorkspaceError(
                            f"The frozen matching rows for {dataset.name} are inconsistent"
                        )
                    if identity_evidence_sink is not None or composite_alias or dataset.dataset_id in identity_provider_ids:
                        identity_source_rows = rows
                    for row in rows:
                        if len(row) != len(key_fields):
                            raise WorkspaceError(
                                f"The frozen matching rows for {dataset.name} are invalid"
                            )
                        value = portable_identity(row)
                        if value:
                            source_counts[value] += 1
                            identity = portable_components(row)
                            if len(identity) == len(key_fields):
                                identity_by_key[value] = identity
                if len(source_counts) > DESTINATION_MATCH_MAX_DISTINCT_KEYS:
                    raise WorkspaceError(
                        f"{dataset.name} has {len(source_counts):,} distinct matching "
                        f"values; destination matching supports up to "
                        f"{DESTINATION_MATCH_MAX_DISTINCT_KEYS:,}"
                    )
                if sum(source_counts.values()) > dataset.row_count:
                    raise WorkspaceError(
                        f"The frozen matching counts for {dataset.name} are inconsistent"
                    )
                selected_source_names = {column.source_name for column in dataset.columns}
                prepared.append(
                    _PreparedModel(
                        dataset_id=dataset.dataset_id,
                        dataset_name=dataset.name,
                        model=dataset.source.model,
                        model_label=source_model.label,
                        source_column_key=source_column_keys[0],
                        source_column_keys=source_column_keys,
                        key_field=key_field.name,
                        key_fields=tuple(field.name for field in key_fields),
                        key_field_label=key_field.label,
                        source_row_count=dataset.row_count,
                        source_counts=source_counts,
                        identity_source_rows=identity_source_rows,
                        direct_integer_rows=direct_integer_rows,
                        source_query_values=tuple(
                            identity_by_key[key] for key in sorted(identity_by_key)
                        ),
                        source_identity_values=tuple(
                            identity_by_key[key]
                            for key in sorted(identity_by_key)
                            if source_counts[key] == 1
                        ),
                        source_fields=tuple(
                            field
                            for field in source_model.fields
                            if (restore_source_fields is None or field.name in restore_source_fields)
                            and (
                                _is_transferable_scalar_field(field, selected_source_names)
                                or (
                                    is_transferable_relationship_field(field, selected_model_names)
                                    and _reviewed_relationship(
                                        source_model.name, field, source_models,
                                        reviewed_decisions, implicit_leaf_exclusions,
                                    )[0]
                                )
                            )
                        ),
                        destination_managed_fields=tuple(
                            sorted(
                                field.name
                                for field in source_model.fields
                                if _is_destination_managed_scalar_field(
                                    field,
                                    selected_source_names,
                                )
                            )
                        ),
                        minimum_identity_fields=(
                            () if hierarchy_spec is not None else
                            tuple(
                                component.field_name
                                for component in governed.components
                                if not component.scope
                            )
                            if governed is not None
                            else tuple(field.name for field in key_fields)
                        ),
                        minimum_identity_relationship_fields=(
                            () if hierarchy_spec is not None else
                            tuple(
                                component.field_name
                                for component in governed.components
                                if component.scope
                            )
                            if governed is not None
                            else ()
                        ),
                        excluded_source_row_numbers=exclusions,
                        destination_handling=destination_handlings[dataset.dataset_id],
                        row_inclusion=policy,
                        rule_excluded_source_row_numbers=rule_excluded,
                        rule_blocked_source_row_numbers=rule_blocked,
                        restore_plan=restore_plan,
                        scope_fields=chosen_scopes[dataset.dataset_id],
                        scope_dataset_ids=hierarchy_dataset_ids,
                        identity_aliases=chosen_aliases[dataset.dataset_id],
                        composite_alias_key_types=tuple(field.type for field in key_fields) if composite_alias else (),
                        hierarchy_spec=hierarchy_spec,
                        hierarchy_key_types=tuple(field.type for field in key_fields) if hierarchy_spec is not None else (),
                        hierarchy_external_scope_allowed=(
                            ordinary_external_scope and governed is None
                            or dataset.dataset_id in saved_reference_scope_ids
                        ),
                    )
                )

            prepared = list(
                self._scope_reference_only_models(
                    workspace.workspace_id,
                    tuple(prepared),
                    source_schema,
                    source_origins or {},
                    relationship_scope,
                )
            )
            prepared = self._prepare_identity_aliases(workspace.workspace_id, prepared)
            prepared = self._prepare_hierarchy_models(workspace.workspace_id, prepared, source_origins or {}, source_schema.odoo_version, source_models)
            models_by_name = {item.model: item for item in prepared}
            for index, item in enumerate(prepared):
                if not item.scope_fields or item.hierarchical_identity:
                    continue
                if len(item.scope_fields) != 1:
                    raise WorkspaceError("Choose one direct relationship matching scope")
                scope_field = item.scope_fields[0]
                if scope_field not in {name for name, _ in scope_candidates.get(item.dataset_id, ())}:
                    raise WorkspaceError(f"Choose a captured direct relationship as the matching scope for {item.model_label}")
                field = next(field for field in item.source_fields if field.name == scope_field)
                parent = models_by_name[field.relation or ""]
                if parent.scope_fields:
                    raise WorkspaceError("Matching within another scoped record type is not yet supported; choose an unscoped parent")
                if item.restore_plan is not None and any(
                    policy.source.name == scope_field and policy.destination.name != scope_field
                    for policy in item.restore_plan.fields
                ):
                    raise WorkspaceError("Restore field mappings cannot rename the matching scope")
                prepared[index] = replace(item, scope_dataset_ids=(parent.dataset_id,))
            if any(relation.related.scope_fields and not relation.related.hierarchical_identity for relation in _prepare_relationships(tuple(prepared), source_schema, relationship_scope)):
                raise WorkspaceError("Links targeting a record type matched within another record are not yet supported")
            model_names = tuple(sorted(item.model for item in prepared))
            if len(model_names) != len(set(model_names)):
                raise WorkspaceError(
                    "Each Odoo record type must have one frozen source table"
                )
            destination = replace(
                transfer_destination_workspace(workspace),
                intended_models=model_names,
            )
            if any(
                is_editable_scalar_projection(field)
                for item in prepared
                for field in item.source_fields
            ):
                if destination.odoo_company is None:
                    raise WorkspaceError(
                        "Choose the destination Odoo company before checking editable "
                        "calculated fields"
                    )
                if read_identity.context_hash != destination.odoo_company.context_hash:
                    raise WorkspaceError(
                        "The destination company context changed; verify the destination "
                        "connection again"
                    )
            expected_target_hash = transfer_destination_identity_hash(workspace)
            if (
                credential_binding_hash
                != workspace.destination_verified_credential_binding_hash
                or read_identity.target_hash != expected_target_hash
                or read_identity.principal_hash
                != workspace.destination_verified_read_principal_hash
                or read_identity.readable_models != model_names
            ):
                raise WorkspaceError(
                    "The destination access changed; verify the destination connection again"
                )

            metadata_requests = tuple(
                MetadataRequest(
                    model=item.model,
                    fields=tuple(sorted(field.name for field in item.source_fields)),
                    all_fields=True,
                    include_unique_constraints=True,
                )
                for item in sorted(prepared, key=lambda current: current.model)
            )
            record_requests = _destination_record_requests(tuple(item for item in prepared if not item.scope_fields or item.hierarchical_identity))
            return prepared, destination, expected_target_hash, metadata_requests, record_requests

        prepared, destination, expected_target_hash, metadata_requests, record_requests = self._run_local(prepare)
        metadata, records = reader(
            destination,
            api_key,
            metadata_requests,
            record_requests,
        )
        for snapshot in (metadata, records):
            if (
                not snapshot.complete
                or snapshot.fingerprint.target_hash != expected_target_hash
                or not assess_odoo_operation(
                    snapshot.fingerprint.odoo_version,
                    OdooOperation.COMPARE,
                ).allowed
            ):
                raise WorkspaceError(
                    "The destination matching read returned a different Odoo target"
                )
            if not same_odoo_major(
                source_schema.odoo_version, snapshot.fingerprint.odoo_version
            ):
                raise WorkspaceError(
                    "Odoo source and destination matching requires the same major version"
                )

        if any(item.scope_fields and not item.hierarchical_identity for item in prepared):
            prepared = self._run_local(lambda: self._prepare_scoped_models(
                workspace.workspace_id, prepared, records, source_origins or {}, metadata,
                allow_incoming=(
                    allow_incoming_direct_scope and restore_plans is None
                    and workspace.saved_restore_generation_id is None and identity_evidence_sink is None
                ),
            ))
            scoped_requests = _destination_record_requests(tuple(item for item in prepared if item.scope_fields and not item.hierarchical_identity))
            if scoped_requests:
                scoped_metadata, scoped_records = reader(destination, api_key, metadata_requests, scoped_requests)
                for snapshot in (scoped_metadata, scoped_records):
                    if (
                        not snapshot.complete
                        or snapshot.fingerprint.target_hash != expected_target_hash
                        or not assess_odoo_operation(snapshot.fingerprint.odoo_version, OdooOperation.COMPARE).allowed
                        or not same_odoo_major(source_schema.odoo_version, snapshot.fingerprint.odoo_version)
                    ):
                        raise WorkspaceError("The scoped destination read returned an unsupported or different Odoo target")
                if (
                    not scoped_metadata.complete or not scoped_records.complete
                    or scoped_metadata.models != metadata.models
                    or scoped_metadata.create_defaults != metadata.create_defaults
                    or scoped_metadata.fingerprint.target_hash != expected_target_hash
                    or scoped_records.fingerprint.target_hash != expected_target_hash
                    or not same_odoo_major(source_schema.odoo_version, scoped_records.fingerprint.odoo_version)
                ):
                    raise WorkspaceError("The scoped destination read changed target or schema evidence")
                metadata = scoped_metadata
                scoped_models = {item.model for item in prepared if item.scope_fields and not item.hierarchical_identity}
                records = replace(
                    records, records={**records.records, **{model: rows for model, rows in scoped_records.records.items() if model in scoped_models}},
                    requested_fields={**records.requested_fields, **{model: fields for model, fields in scoped_records.requested_fields.items() if model in scoped_models}},
                    fingerprint=scoped_records.fingerprint, content_hash=None,
                )

        prepared = self._prepare_hierarchy_targets(prepared, records, metadata)

        model_results: list[DestinationModelMatch] = []
        create_field_decisions: list[DestinationCreateFieldDecision] = []
        create_field_values: list[DestinationCreateFieldEvidenceValue] = []
        destination_counts: dict[str, Counter[str]] = {}
        identity_targets: dict[str, dict[str, int]] | None = (
            {} if identity_evidence_sink is not None else None
        )
        identity_unresolved: dict[str, bool] = {}
        for item in sorted(prepared, key=lambda current: current.model):
            targets = (
                identity_targets.setdefault(item.dataset_id, {})
                if identity_targets is not None else None
            )
            result, counts, decisions, values = self._result(
                item, metadata, records, tuple(prepared), identity_targets=targets,
            )
            model_results.append(result)
            create_field_decisions.extend(decisions)
            create_field_values.extend(values)
            destination_counts[item.model] = counts
            if identity_targets is not None:
                identity_unresolved[item.dataset_id] = _protected_identity_read_unresolved(
                    item, result, source_models[item.model], metadata, records,
                )
        def finish_local():
            # Use the already authenticated identity rows when requested.
            # No database owner is retained across remote I/O.
            relationships = self._relationship_results(
                workspace.workspace_id, tuple(prepared), source_schema,
                source_origins or {}, destination_counts, relationship_scope,
            )
            if identity_targets is None:
                return relationships, ()
            identity_models = tuple(
                self._identity_model_evidence(
                    item,
                    destination_counts[item.model], identity_targets[item.dataset_id],
                    destination_unresolved=identity_unresolved[item.dataset_id],
                )
                for item in sorted(prepared, key=lambda current: current.model)
            )
            return relationships, identity_models

        relationships, identity_models = self._run_local(finish_local)
        recorded_at = datetime.now(UTC)
        schema_snapshot_hash, semantic_schema_hash = _matching_snapshot_hashes(
            metadata_snapshot_payload(metadata), semantic=semantic_snapshot_sink is not None,
        )
        record_snapshot_hash, semantic_record_hash = _matching_snapshot_hashes(
            record_snapshot_payload(records), semantic=semantic_snapshot_sink is not None,
        )
        identity_alias_values = tuple(
            DestinationIdentityAliasEvidenceValue(item.dataset_id, item.model, item.identity_aliases, item.identity_alias_binding)
            for item in sorted(prepared, key=lambda item: (item.model, item.dataset_id))
            if item.identity_alias_binding is not None
        )
        identity_alias_evidence = (
            DestinationIdentityAliasEvidence(
                evidence_id=str(uuid4()), workspace_id=workspace.workspace_id,
                source_selection_hash=selection.content_hash, source_schema_hash=source_schema.content_hash,
                destination_target_hash=expected_target_hash, destination_credential_binding_hash=credential_binding_hash,
                destination_read_principal_hash=read_identity.principal_hash,
                destination_read_permission_hash=read_identity.permission_hash,
                destination_read_context_hash=read_identity.context_hash,
                destination_schema_snapshot_hash=schema_snapshot_hash,
                destination_record_snapshot_hash=record_snapshot_hash,
                values=identity_alias_values, recorded_at=recorded_at,
            ) if identity_alias_values else None
        )
        create_field_evidence = (
            DestinationCreateFieldEvidence(
                evidence_id=str(uuid4()),
                workspace_id=workspace.workspace_id,
                source_selection_hash=selection.content_hash,
                source_schema_hash=source_schema.content_hash,
                destination_target_hash=expected_target_hash,
                destination_read_principal_hash=read_identity.principal_hash,
                destination_read_context_hash=read_identity.context_hash,
                destination_schema_snapshot_hash=schema_snapshot_hash,
                values=tuple(
                    sorted(create_field_values, key=lambda current: current.key)
                ),
                recorded_at=recorded_at,
            )
            if create_field_values
            else None
        )
        plan = DestinationMatchPlan(
            workspace_id=workspace.workspace_id,
            source_selection_hash=selection.content_hash,
            source_schema_hash=source_schema.content_hash,
            destination_target_hash=expected_target_hash,
            destination_credential_binding_hash=credential_binding_hash,
            destination_read_principal_hash=read_identity.principal_hash,
            destination_read_permission_hash=read_identity.permission_hash,
            destination_read_context_hash=read_identity.context_hash,
            destination_schema_snapshot_hash=schema_snapshot_hash,
            destination_record_snapshot_hash=record_snapshot_hash,
            model_matches=tuple(model_results),
            recorded_at=recorded_at,
            recorded_by=recorded_by,
            relationship_matches=relationships,
            create_field_decisions=tuple(
                sorted(create_field_decisions, key=lambda current: current.key)
            ),
            create_field_evidence_id=(
                create_field_evidence.evidence_id if create_field_evidence else None
            ),
            create_field_evidence_hash=(
                create_field_evidence.content_hash if create_field_evidence else None
            ),
            create_field_evidence=create_field_evidence,
            identity_alias_bindings=identity_alias_evidence.public_bindings if identity_alias_evidence else (),
            identity_alias_evidence_id=identity_alias_evidence.evidence_id if identity_alias_evidence else None,
            identity_alias_evidence_hash=identity_alias_evidence.content_hash if identity_alias_evidence else None,
            identity_alias_evidence=identity_alias_evidence,
        )
        if (
            row_inclusion_confirmation_hash == plan.row_inclusion_scope_hash
            and plan.row_inclusion_confirmable
        ):
            plan = replace(plan, row_inclusion_confirmation_hash=row_inclusion_confirmation_hash)
        try:
            compile_odoo_relationship_datasets(
                plan,
                relationship_scope=relationship_scope,
            )
        except OdooRelationshipCompilationError as error:
            raise WorkspaceError(str(error)) from error
        if semantic_snapshot_sink is not None:
            semantic_snapshot_sink((semantic_schema_hash, semantic_record_hash))
        if record_snapshot_sink is not None:
            record_snapshot_sink(records)
        if identity_evidence_sink is not None:
            identity_evidence_sink(DestinationMatchIdentityEvidence(
                plan.content_hash, destination_binding_hash, identity_models,
                protected_matching_origins_hash(source_origins or {}),
                relationship_scope.content_hash if relationship_scope is not None else None,
            ))
        return plan

    def _prepare_identity_aliases(
        self, workspace_id: str, prepared: list[_PreparedModel],
    ) -> list[_PreparedModel]:
        """Keep frozen source keys while deriving reviewed no-write lookup keys."""

        result: list[_PreparedModel] = []
        for item in prepared:
            if not item.identity_aliases:
                result.append(item)
                continue
            if item.scope_fields:
                raise WorkspaceError("Identity aliases currently require an unscoped reference record type")
            rows = self._identity_source_rows(workspace_id, item)
            if len(rows) != item.source_row_count:
                raise WorkspaceError("The source rows for the reviewed identity aliases changed")
            omitted = set(item.omitted_source_row_numbers)
            source = tuple(portable_components(row) for number, row in enumerate(rows, 1) if number not in omitted)
            try:
                resolved = resolve_transfer_identity_aliases(source, key_fields=item.key_fields, destination_handling=item.destination_handling, aliases=item.identity_aliases)
            except ValueError as error:
                raise WorkspaceError(str(error)) from error
            destination_by_source = {
                portable_identity(original): destination
                for original, destination in zip(resolved.source_identities, resolved.destination_identities, strict=True)
            }
            source_by_destination = {portable_identity(destination): source for source, destination in destination_by_source.items()}
            keys = tuple(sorted(item.source_counts))
            result.append(replace(
                item, identity_aliases=resolved.aliases, identity_alias_binding=resolved.binding,
                destination_identity_by_source=destination_by_source,
                source_token_by_destination=source_by_destination, source_query_keys=keys,
                source_query_values=tuple(destination_by_source[key] for key in keys),
            ))
        return result

    def _prepare_hierarchy_models(
        self, workspace_id: str, prepared: list[_PreparedModel],
        origins: Mapping[str, tuple[OdooOriginBatch, ...]],
        source_version: str,
        source_models: Mapping[str, SchemaModel],
    ) -> list[_PreparedModel]:
        """Replace scalar counts with complete captured hierarchy identities."""
        result = []
        by_id = {item.dataset_id: item for item in prepared}
        for item in prepared:
            spec = item.hierarchy_spec
            if spec is None:
                result.append(item)
                continue
            rows = self._source_values.source_condition_rows(workspace_id, item.dataset_id, item.source_column_keys)
            if len(rows) != item.source_row_count or any(len(row) != len(spec.key_fields) for row in rows):
                raise WorkspaceError(f"The frozen hierarchy identities are incomplete for {item.model_label}")
            item_origins = origins.get(item.dataset_id, ())
            external_scopes: tuple[BusinessReference, ...] | None = None
            external_key_fields: tuple[str, ...] = ()
            external_key_types: tuple[str, ...] = ()
            if has_populated_hierarchy_external_scope(spec, item_origins) and item.hierarchy_external_scope_allowed:
                if item.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS | {DESTINATION_HIERARCHY_UPDATE_HANDLING}:
                    raise WorkspaceError("Populated hierarchy scopes require every hierarchy record to already exist")
                provider = by_id[item.scope_dataset_ids[1]]
                if (
                    provider.scope_fields
                    or provider.identity_aliases
                    or provider.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS
                ):
                    raise WorkspaceError("Choose an unscoped existing-only external hierarchy provider without identity aliases")
                provider_fields = {field.name: field for field in source_models[provider.model].fields}
                if problem := hierarchy_external_scope_key_problem(provider.key_fields, provider_fields):
                    raise WorkspaceError(problem)
                external_key_fields = provider.key_fields
                external_key_types = tuple(provider_fields[name].type for name in external_key_fields)
                scopes = captured_scope_references(
                    parent_model=provider.model, parent_fields=external_key_fields,
                    parent_values=self._identity_source_rows(workspace_id, provider),
                    parent_origins=origins.get(provider.dataset_id, ()),
                    owner_origins=item_origins, scope_field=spec.scope_fields[1],
                    owner_row_count=item.source_row_count,
                    excluded_parent_rows=provider.omitted_source_row_numbers,
                )
                external_scopes = tuple(scope[0] for scope in scopes)
            try:
                references = captured_hierarchy_references(
                    spec, key_rows=rows, origins=item_origins,
                    external_scopes=external_scopes, external_key_fields=external_key_fields,
                )
                tokens = tuple(
                    hierarchy_identity_token(spec, reference, external_key_fields=external_key_fields)
                    for reference in references
                )
            except HierarchyTransferIdentityError as error:
                raise WorkspaceError(str(error)) from error
            if item.omitted_source_row_numbers:
                raise WorkspaceError(f"Keep every captured record and parent in the hierarchy of {item.model_label}")
            major = recognize_odoo_version(source_version).major
            if major is None:
                raise WorkspaceError("Verify the Odoo major before checking the captured hierarchy")
            counts = Counter(tokens)
            result.append(replace(
                item, source_counts=counts,
                source_query_values=(), source_identity_values=(),
                hierarchy_source_tokens=tokens,
                hierarchy_external_key_fields=external_key_fields,
                hierarchy_external_key_types=external_key_types,
                hierarchy_external_references=external_scopes or (),
                hierarchy_request_batches=_hierarchy_lookup_batches(spec, references, tokens, odoo_major=major),
            ))
        return result

    @staticmethod
    def _prepare_hierarchy_targets(
        prepared: list[_PreparedModel], records: RecordSnapshot, metadata: MetadataSnapshot,
    ) -> list[_PreparedModel]:
        """Reconstruct the exact destination hierarchy from returned native fields."""
        result = []
        for item in prepared:
            spec = item.hierarchy_spec
            if spec is None:
                result.append(item)
                continue
            try:
                external_targets = None
                if item.hierarchy_external_key_fields:
                    provider_model = spec.scope_models[1]
                    provider_metadata = metadata.models.get(provider_model)
                    fields = provider_metadata.fields if provider_metadata is not None else {}
                    if (
                        hierarchy_external_scope_key_problem(item.hierarchy_external_key_fields, fields, require_exportable=False)
                        or tuple(fields[name].type for name in item.hierarchy_external_key_fields) != item.hierarchy_external_key_types
                    ):
                        raise WorkspaceError("The destination external hierarchy scope key capability changed")
                    external_targets = hierarchy_external_scope_targets(
                        spec, item.hierarchy_external_references, records.records.get(provider_model, ()),
                        key_fields=item.hierarchy_external_key_fields,
                    )
                references = hierarchy_record_references(
                    spec, records.records.get(item.model, ()), external_targets=external_targets,
                    external_key_fields=item.hierarchy_external_key_fields,
                )
                unexpected = any(
                    hierarchy_identity_token(spec, reference, external_key_fields=item.hierarchy_external_key_fields) not in item.source_counts
                    for reference in references.values()
                )
            except HierarchyTransferIdentityError as error:
                raise WorkspaceError(str(error)) from error
            if unexpected:
                raise WorkspaceError(f"The destination returned {item.model_label} records outside the reviewed hierarchy")
            result.append(replace(item, hierarchy_target_references=references))
        return result

    def _prepare_scoped_models(
        self, workspace_id: str, prepared: list[_PreparedModel], records: RecordSnapshot,
        origins: Mapping[str, tuple[OdooOriginBatch, ...]],
        metadata: MetadataSnapshot,
        *, allow_incoming: bool,
    ) -> list[_PreparedModel]:
        """Close protected parent crosswalks before exact bounded child reads."""

        by_id = {item.dataset_id: item for item in prepared}
        values: dict[str, tuple[tuple[str | None, ...], ...]] = {}

        def source_values(item: _PreparedModel) -> tuple[tuple[str | None, ...], ...]:
            if item.dataset_id not in values:
                rows = self._identity_source_rows(workspace_id, item)
                if len(rows) != item.source_row_count or any(len(row) != len(item.key_fields) for row in rows):
                    raise WorkspaceError("The captured matching-scope values are incomplete")
                values[item.dataset_id] = rows
            return values[item.dataset_id]

        result: list[_PreparedModel] = []
        for item in prepared:
            if not item.scope_fields or item.hierarchical_identity:
                result.append(item)
                continue
            parent = by_id[item.scope_dataset_ids[0]]
            integer_key = item.direct_integer_rows is not None
            if integer_key:
                destination_model = metadata.models.get(item.model)
                fields = destination_model.fields if destination_model is not None else {}
                problem = direct_scoped_integer_key_problem(
                    fields.get(item.key_field), fields.get(item.scope_fields[0]),
                    parent.model, require_exportable=False,
                )
                if problem is not None:
                    raise WorkspaceError(f"{item.model_label}: {problem}")
            scopes = captured_scope_references(
                parent_model=parent.model, parent_fields=parent.key_fields,
                parent_values=source_values(parent), parent_origins=origins.get(parent.dataset_id, ()),
                owner_origins=origins.get(item.dataset_id, ()), scope_field=item.scope_fields[0],
                owner_row_count=item.source_row_count, excluded_parent_rows=parent.omitted_source_row_numbers,
                excluded_owner_rows=item.omitted_source_row_numbers,
            )
            parent_targets: dict[str, list[int]] = {}
            for record in records.records.get(parent.model, ()):
                parent_targets.setdefault(record_identity(record.values, parent.key_fields), []).append(record.odoo_id)
            references: dict[int, BusinessReference] = {}
            target_by_key: dict[str, int | None] = {}
            incoming_qualified = False
            for scope in scopes:
                if not scope:
                    continue
                reference = scope[0]
                token = portable_identity(reference.key)
                if token in target_by_key:
                    continue
                destination_key = parent.destination_identity_by_source.get(token, portable_components(reference.key))
                matches = parent_targets.get(portable_identity(destination_key), ())
                if not matches and (
                    allow_incoming and len(item.key_fields) == len(parent.key_fields) == 1
                    and item.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS
                    and parent.destination_handling in {"transfer", "reuse_or_create"}
                    and not item.identity_aliases and not parent.identity_aliases
                ):
                    if not incoming_qualified:
                        source_fields = {field.name: field for field in item.source_fields}
                        source_parent_fields = {field.name: field for field in parent.source_fields}
                        destination_fields = metadata.models[item.model].fields if item.model in metadata.models else {}
                        destination_parent_fields = metadata.models[parent.model].fields if parent.model in metadata.models else {}
                        for fields, parent_fields, exportable in (
                            (source_fields, source_parent_fields, True),
                            (destination_fields, destination_parent_fields, False),
                        ):
                            problem = direct_scope_creation_problem(
                                fields.get(item.key_field), fields.get(item.scope_fields[0]),
                                parent_fields.get(parent.key_field), parent.model,
                                require_exportable=exportable,
                            )
                            if problem is not None:
                                raise WorkspaceError(problem)
                        if (
                            source_fields[item.key_field].type != destination_fields[item.key_field].type
                            or source_parent_fields[parent.key_field].type != destination_parent_fields[parent.key_field].type
                        ):
                            raise WorkspaceError("Creating the matching-scope parent requires compatible key field types")
                        incoming_qualified = True
                    # Exact parent absence establishes child absence without
                    # guessing an instance ID or issuing an impossible lookup.
                    target_by_key[token] = None
                    continue
                if len(matches) != 1:
                    raise WorkspaceError("The matching-scope parent must already match exactly one destination record; create missing parents in a separate transfer first")
                references[matches[0]] = reference
                target_by_key[token] = matches[0]
            counts: Counter[str] = Counter()
            queries: dict[str, tuple[bool | int | float | str, ...]] = {}
            identities: dict[str, tuple[bool | int | float | str, ...]] = {}
            omitted = set(item.omitted_source_row_numbers)
            owner_rows = item.direct_integer_rows if item.direct_integer_rows is not None else source_values(item)
            for number, (row, scope) in enumerate(zip(owner_rows, scopes, strict=True), 1):
                if number in omitted:
                    continue
                token = scoped_identity(row, scope, integer_key=integer_key)
                if not token:
                    continue
                counts[token] += 1
                key = scoped_integer_components(row) if integer_key else portable_components(row)
                target_id = target_by_key[portable_identity(scope[0].key)]
                if target_id is not None:
                    queries[token] = (*key, target_id)
                identities[token] = key
            if len(counts) > DESTINATION_MATCH_MAX_DISTINCT_KEYS:
                raise WorkspaceError("The scoped matching identity count exceeds the approved source limit")
            result.append(replace(
                item, source_counts=counts, source_scope_values=scopes,
                destination_scope_references=references, source_query_keys=tuple(sorted(queries)),
                source_query_values=tuple(queries[key] for key in sorted(queries)),
                source_identity_values=tuple(identities[key] for key in sorted(identities) if counts[key] == 1),
                minimum_identity_relationship_fields=tuple(sorted(set(item.minimum_identity_relationship_fields) | set(item.scope_fields))),
            ))
        return result

    def _scope_reference_only_models(
        self,
        workspace_id: str,
        prepared: tuple[_PreparedModel, ...],
        source_schema: MatchingSourceSchema,
        source_origins: Mapping[str, tuple[OdooOriginBatch, ...]],
        relationship_scope: OdooRelationshipScope | None,
    ) -> tuple[_PreparedModel, ...]:
        """Keep only destination-setup rows reached by selected relationships.

        A reference-only dataset supplies portable keys for relationships such
        as ``mrp.bom.company_id``.  It is not an independent transfer root.
        The closure also follows reference-only owners so a referenced setup
        record can safely retain another destination-owned dependency.
        """

        reference_dataset_ids = {
            item.dataset_id
            for item in prepared
            if item.destination_handling == "reference_only"
            and not item.hierarchical_identity
        }
        if not reference_dataset_ids:
            return prepared

        relationships = _prepare_relationships(prepared, source_schema, relationship_scope)
        active_rows: dict[str, set[int]] = {
            item.dataset_id: (
                set()
                if item.dataset_id in reference_dataset_ids
                else set(range(1, item.source_row_count + 1))
                - set(item.omitted_source_row_numbers)
            )
            for item in prepared
        }
        row_by_odoo_id: dict[str, dict[int, int]] = {}
        for item in prepared:
            if item.dataset_id not in reference_dataset_ids:
                continue
            batches = source_origins.get(item.dataset_id)
            if batches is None:
                continue
            identifiers = _ordered_origin_ids(
                batches,
                expected_rows=item.source_row_count,
                dataset_name=item.dataset_name,
            )
            row_by_odoo_id[item.dataset_id] = {
                identifier: row_number
                for row_number, identifier in enumerate(identifiers, start=1)
            }

        changed = True
        while changed:
            changed = False
            for relationship in relationships:
                related_id = relationship.related.dataset_id
                if related_id not in reference_dataset_ids:
                    continue
                owner_batches = source_origins.get(relationship.owner.dataset_id)
                related_rows = row_by_odoo_id.get(related_id)
                if owner_batches is None or related_rows is None:
                    continue
                columns = _ordered_relationship_values(
                    owner_batches,
                    relationship,
                )
                if columns is None:
                    continue
                owner_rows = active_rows[relationship.owner.dataset_id]
                explicit_exclusions = set(
                    relationship.related.omitted_source_row_numbers
                )
                for owner_row_number in tuple(sorted(owner_rows)):
                    if owner_row_number > len(columns):
                        raise WorkspaceError(
                            "The protected relationship rows for "
                            f"{relationship.owner.dataset_name} are inconsistent"
                        )
                    for identifier in columns[owner_row_number - 1]:
                        related_row_number = related_rows.get(identifier)
                        if (
                            related_row_number is not None
                            and related_row_number not in explicit_exclusions
                            and related_row_number not in active_rows[related_id]
                        ):
                            active_rows[related_id].add(related_row_number)
                            changed = True

        scoped: list[_PreparedModel] = []
        for item in prepared:
            if item.dataset_id not in reference_dataset_ids:
                scoped.append(item)
                continue
            rows = self._identity_source_rows(workspace_id, item)
            if len(rows) != item.source_row_count or any(
                len(row) != len(item.key_fields) for row in rows
            ):
                raise WorkspaceError(
                    f"The frozen matching rows for {item.dataset_name} are inconsistent"
                )
            referenced_rows = active_rows[item.dataset_id]
            explicit_exclusions = set(item.omitted_source_row_numbers)
            unreferenced_rows = tuple(
                row_number
                for row_number in range(1, item.source_row_count + 1)
                if row_number not in referenced_rows
                and row_number not in explicit_exclusions
            )
            source_counts: Counter[str] = Counter()
            identity_by_key: dict[str, tuple[bool | int | float | str, ...]] = {}
            for row_number in sorted(referenced_rows):
                row = rows[row_number - 1]
                value = portable_identity(row)
                if not value:
                    continue
                source_counts[value] += 1
                identity = portable_components(row)
                if len(identity) == len(item.key_fields):
                    identity_by_key[value] = identity
            scoped.append(
                replace(
                    item,
                    source_counts=source_counts,
                    source_query_values=tuple(
                        identity_by_key[key] for key in sorted(identity_by_key)
                    ),
                    source_identity_values=tuple(
                        identity_by_key[key]
                        for key in sorted(identity_by_key)
                        if source_counts[key] == 1
                    ),
                    unreferenced_source_row_numbers=unreferenced_rows,
                )
            )
        return tuple(scoped)

    def _result(
        self,
        item: _PreparedModel,
        metadata: MetadataSnapshot,
        records: RecordSnapshot,
        prepared: tuple[_PreparedModel, ...],
        *,
        identity_targets: dict[str, int] | None = None,
    ) -> tuple[
        DestinationModelMatch,
        Counter[str],
        tuple[DestinationCreateFieldDecision, ...],
        tuple[DestinationCreateFieldEvidenceValue, ...],
    ]:
        destination_model = metadata.models.get(item.model)
        compatible: list[str] = []
        missing: list[str] = []
        incompatible: list[str] = []
        destination_fields = destination_model.fields if destination_model else {}
        target_policy = governed_transfer_identity(destination_model, odoo_version=metadata.fingerprint.odoo_version) if destination_model is not None else None
        if target_policy is not None and target_policy.problem is not None:
            raise WorkspaceError(target_policy.problem)
        if target_policy is not None and target_policy.hierarchy_spec != item.hierarchy_spec:
            raise WorkspaceError(f"The governed destination identity changed for {item.model_label}. Review the source and destination fields again.")
        if target_policy is not None and target_policy.comparison_field is not None and item.key_fields != (target_policy.comparison_field,):
            raise WorkspaceError(f"The governed destination comparison field changed for {item.model_label}")
        if item.hierarchy_spec is not None:
            problem = hierarchy_identity_schema_problem(item.hierarchy_spec, destination_fields, require_exportable=False)
            if problem is not None:
                raise WorkspaceError(f"{item.model_label}: {problem}")
            if tuple(destination_fields[name].type for name in item.key_fields) != item.hierarchy_key_types:
                raise WorkspaceError(f"The destination hierarchy key field types changed for {item.model_label}")
        if item.composite_alias_key_types and any(
            (field := destination_fields.get(name)) is None
            or field.type != kind
            or not is_composite_identity_alias_field(field)
            for name, kind in zip(item.key_fields, item.composite_alias_key_types, strict=True)
        ):
            raise WorkspaceError("The destination composite reference key fields or their capabilities changed.")
        restore_fields = (
            {field.source.name: field for field in item.restore_plan.fields}
            if item.restore_plan is not None else {}
        )
        if item.restore_plan is not None:
            _validate_restore_destination(item.restore_plan, destination_fields)
        target_rows = records.records.get(item.model, ())
        destination_counts: Counter[str] = Counter()
        source_keys = set(item.source_counts)
        for row in target_rows:
            value = _prepared_record_identity(item, row)
            if value in source_keys:
                destination_counts[value] += 1
                if identity_targets is not None:
                    identity_targets.setdefault(value, row.odoo_id)
        matched_keys = set(destination_counts)
        source_value_rows = sum(item.source_counts.values())
        create_count = len(source_keys - matched_keys)
        hierarchy_update = item.hierarchical_identity and item.destination_handling in DESTINATION_HIERARCHY_UPDATE_HANDLINGS
        hierarchy_upsert = item.hierarchical_identity and item.destination_handling == DESTINATION_HIERARCHY_UPSERT_HANDLING
        create_hierarchy = (
            item.hierarchy_spec is not None and create_count > 0
            and (item.destination_handling in DESTINATION_CREATE_ONLY_HANDLINGS or hierarchy_upsert)
        )
        update_field_names: set[str] = set()
        hierarchy_identity_fields = {*item.key_fields, *item.scope_fields}
        for source_field in item.source_fields:
            restored = restore_fields.get(source_field.name)
            target_name = restored.destination.name if restored is not None else source_field.name
            destination_field = destination_fields.get(target_name)
            update_scalar = hierarchy_update and (
                source_field.name not in hierarchy_identity_fields
                and source_field.relation is None
                and source_field.type not in {"many2one", "many2many", "one2many"}
            )
            if hierarchy_update and not update_scalar and not (
                hierarchy_upsert and create_count and (
                    source_field.name in hierarchy_identity_fields
                    or source_field.required
                    or (destination_field is not None and destination_field.required)
                )
            ):
                continue
            if update_scalar:
                update_field_names.add(source_field.name)
            if destination_field is None:
                missing.append(source_field.name)
            elif (
                destination_field.type != source_field.type
                or destination_field.relation != source_field.relation
                or destination_field.readonly
                or (
                    is_editable_scalar_projection(source_field)
                    and not is_editable_scalar_field(destination_field)
                )
                or (destination_field.required and not source_field.required and restored is None)
                or (update_scalar and (
                    not is_hierarchy_update_scalar_field(source_field)
                    or not is_hierarchy_update_scalar_field(destination_field)
                ))
            ):
                incompatible.append(source_field.name)
            else:
                compatible.append(source_field.name)

        if hierarchy_update:
            if create_count and not hierarchy_upsert:
                raise WorkspaceError(
                    f"{item.model_label} must already exist in the destination hierarchy before updating values. "
                    "Choose create missing records separately."
                )
            if not update_field_names:
                raise WorkspaceError(
                    f"Choose at least one editable non-identity scalar field for {item.model_label}."
                )
        if create_hierarchy and item.restore_plan is not None:
            raise WorkspaceError("Creating missing hierarchy records during saved-data restoration requires a separate reviewed capability")
        if item.identity_aliases and any(destination_counts.get(key, 0) != 1 for key in source_keys):
            raise WorkspaceError("Each reviewed identity alias must resolve to exactly one existing destination record")
        identity_fields = set(item.minimum_identity_fields)
        identity_relationships = set(item.minimum_identity_relationship_fields)
        if create_hierarchy and item.hierarchy_spec is not None:
            identity_fields.update(item.hierarchy_spec.key_fields)
            identity_relationships.update(item.hierarchy_spec.scope_fields)
        unwritable_identity_fields = (identity_fields | identity_relationships) - set(compatible)
        if (
            create_count
            and item.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS
            and unwritable_identity_fields
        ):
            fields = ", ".join(sorted(unwritable_identity_fields))
            raise WorkspaceError(
                f"{item.model_label} cannot create missing destination records "
                f"because its identity field(s) are not writable and compatible: "
                f"{fields}"
            )
        unresolved, decisions, values = (
            _create_field_defaults(
                item,
                metadata,
                tuple(
                    restore_fields[name].destination.name if name in restore_fields else name
                    for name in compatible
                ),
                records,
                tuple(candidate for candidate in prepared if not candidate.scope_fields),
            )
            if create_count
            and item.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS
            else ((), (), ())
        )
        if item.restore_plan is not None and create_count and item.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS and not item.hierarchical_identity:
            unresolved, decisions, values = _restore_create_defaults(
                item, metadata, unresolved, decisions, values
            )
        compared_field_names = set(compatible) | set(missing) | set(incompatible)
        compatible_field_names = set(compatible)
        hook_input_fields = required_create_hook_inputs(
            item.model,
            frozenset(compatible_field_names),
        )
        minimum_create_relationship_fields = {
            source_field.name
            for source_field in item.source_fields
            if source_field.type in {"many2one", "many2many"}
            and (
                source_field.required
                or (
                    (destination_field := destination_fields.get(
                        restore_fields[source_field.name].destination.name
                        if source_field.name in restore_fields else source_field.name
                    ))
                    is not None
                    and destination_field.required
                )
            )
        } | identity_relationships
        minimum_create_fields = tuple(
            sorted(
                identity_fields.intersection(compared_field_names)
                | set(hook_input_fields).intersection(compared_field_names)
                | {
                    source_field.name
                    for source_field in item.source_fields
                    if source_field.type not in {"many2one", "many2many", "one2many"}
                    and (
                        (destination_field := destination_fields.get(
                            restore_fields[source_field.name].destination.name
                            if source_field.name in restore_fields else source_field.name
                        ))
                        is not None
                        and destination_field.required
                    )
                }
            )
        )
        result = DestinationModelMatch(
            dataset_id=item.dataset_id,
            dataset_name=item.dataset_name,
            model=item.model,
            model_label=item.model_label,
            source_column_key=item.source_column_key,
            key_field=item.key_field,
            key_field_label=item.key_field_label,
            source_row_count=item.included_source_row_count,
            source_distinct_key_count=len(item.source_counts),
            source_blank_row_count=max(
                0, item.included_source_row_count - source_value_rows
            ),
            source_duplicate_key_count=sum(
                1 for count in item.source_counts.values() if count > 1
            ),
            destination_existing_key_count=len(matched_keys),
            destination_duplicate_key_count=sum(
                1 for count in destination_counts.values() if count > 1
            ),
            destination_create_key_count=create_count,
            destination_key_binding_hash=_destination_key_binding_hash(
                item,
                target_rows,
            ),
            compatible_fields=tuple(sorted(compatible)),
            missing_fields=tuple(sorted(missing)),
            incompatible_fields=tuple(sorted(incompatible)),
            destination_managed_fields=item.destination_managed_fields,
            unresolved_create_fields=unresolved,
            requires_workflow_handler=bool(
                destination_model is not None
                and (state_field := destination_model.fields.get("state")) is not None
                and state_field.type == "selection"
            ),
            destination_limit_reached=_destination_chunk_limit_reached(
                item,
                target_rows,
            ),
            source_column_keys=item.source_column_keys,
            key_fields=item.key_fields,
            scope_fields=item.scope_fields,
            scope_dataset_ids=item.scope_dataset_ids,
            excluded_source_row_numbers=item.excluded_source_row_numbers,
            unreferenced_source_row_numbers=(item.unreferenced_source_row_numbers),
            destination_handling=item.destination_handling,
            row_inclusion=item.row_inclusion,
            rule_excluded_source_row_numbers=item.rule_excluded_source_row_numbers,
            rule_blocked_source_row_numbers=item.rule_blocked_source_row_numbers,
            minimum_create_fields=() if hierarchy_update and not create_hierarchy else minimum_create_fields,
            minimum_create_relationship_fields=(
                () if hierarchy_update and not create_hierarchy else tuple(sorted(minimum_create_relationship_fields))
            ),
        )
        return result, destination_counts, decisions, values

    def _identity_source_rows(
        self, workspace_id: str, item: _PreparedModel,
    ) -> tuple[tuple[str | None, ...], ...]:
        """Reuse checked opt-in keys; keep ordinary reads on their current path."""
        if item.identity_source_rows is not None:
            return item.identity_source_rows
        return self._source_values.source_key_tuples(
            workspace_id, item.dataset_id, item.source_column_keys,
        )

    def _identity_model_evidence(
        self,
        item: _PreparedModel,
        destination_counts: Mapping[str, int],
        identity_targets: Mapping[str, int],
        *,
        destination_unresolved: bool,
    ) -> DestinationModelIdentityEvidence:
        """Rejoin exact prepared identities to context-local source positions."""
        omitted = set(item.omitted_source_row_numbers)
        if item.hierarchical_identity:
            tokens = item.hierarchy_source_tokens
        else:
            rows = item.identity_source_rows
            if rows is None or len(rows) != item.source_row_count or any(
                len(row) != len(item.key_fields) for row in rows
            ):
                raise WorkspaceError("The protected source identity rows changed")
            if item.scope_fields:
                scopes = item.source_scope_values
                if len(scopes) != len(rows) or any(
                    len(scope) != len(item.scope_fields)
                    for ordinal, scope in enumerate(scopes, 1)
                    if ordinal not in omitted
                ):
                    raise WorkspaceError("The protected source identity scopes changed")
                tokens = tuple(
                    scoped_identity(row, scope) if ordinal not in omitted else ""
                    for ordinal, (row, scope) in enumerate(zip(rows, scopes, strict=True), 1)
                )
            else:
                tokens = tuple(portable_identity(row) for row in rows)
        if len(tokens) != item.source_row_count or Counter(
            token for ordinal, token in enumerate(tokens, 1) if token and ordinal not in omitted
        ) != item.source_counts:
            raise WorkspaceError("The protected source identity rows differ from matching")
        return DestinationModelIdentityEvidence(
            item.dataset_id, item.model,
            tuple(
                _identity_row_evidence(
                    ordinal, token, ordinal in omitted, item.source_counts,
                    destination_counts, identity_targets, destination_unresolved,
                )
                for ordinal, token in enumerate(tokens, 1)
            ),
        )

    def _relationship_results(
        self,
        workspace_id: str,
        prepared: tuple[_PreparedModel, ...],
        source_schema: MatchingSourceSchema,
        source_origins: Mapping[str, tuple[OdooOriginBatch, ...]],
        destination_counts: Mapping[str, Counter[str]],
        relationship_scope: OdooRelationshipScope | None,
    ) -> tuple[DestinationRelationshipMatch, ...]:
        """Resolve protected source IDs to portable selected business keys."""

        relationships = _prepare_relationships(prepared, source_schema, relationship_scope)
        if not relationships:
            return ()
        id_to_key: dict[str, dict[int, str | None]] = {}
        for item in prepared:
            if item.hierarchical_identity:
                rows = item.hierarchy_source_tokens
            elif item.direct_integer_rows is not None:
                # The scoped row is never an admitted incoming relation target.
                # Reuse the raw projection instead of rescanning frozen data.
                rows = tuple(
                    scoped_identity(row, scope, integer_key=True) if scope else ""
                    for row, scope in zip(item.direct_integer_rows, item.source_scope_values, strict=True)
                )
            elif item.identity_source_rows is not None:
                rows = tuple(
                    (row[0] if len(item.key_fields) == 1 else portable_identity(row))
                    for row in item.identity_source_rows
                )
            elif len(item.key_fields) == 1:
                rows = self._source_values.source_key_rows(
                    workspace_id,
                    item.dataset_id,
                    item.source_column_key,
                )
            else:
                rows = tuple(
                    portable_identity(row)
                    for row in self._source_values.source_key_tuples(
                        workspace_id,
                        item.dataset_id,
                        item.source_column_keys,
                    )
                )
            if len(rows) != item.source_row_count:
                raise WorkspaceError(
                    f"The frozen matching rows for {item.dataset_name} are inconsistent"
                )
            batches = source_origins.get(item.dataset_id)
            if batches is not None:
                identifiers = _ordered_origin_ids(
                    batches,
                    expected_rows=item.source_row_count,
                    dataset_name=item.dataset_name,
                )
                excluded = set(item.omitted_source_row_numbers)
                id_to_key[item.dataset_id] = {
                    identifier: key
                    for index, (identifier, key) in enumerate(
                        zip(identifiers, rows, strict=True),
                        start=1,
                    )
                    if index not in excluded
                }

        results: list[DestinationRelationshipMatch] = []
        for relationship in relationships:
            owner_batches = source_origins.get(relationship.owner.dataset_id)
            related_keys = id_to_key.get(relationship.related.dataset_id)
            if owner_batches is None or related_keys is None:
                results.append(_unavailable_relationship_result(relationship))
                continue
            columns = _ordered_relationship_values(
                owner_batches,
                relationship,
            )
            if columns is None:
                if relationship.owner.source_row_count == 0:
                    columns = ()
                else:
                    results.append(_unavailable_relationship_result(relationship))
                    continue
            if len(columns) != relationship.owner.source_row_count:
                raise WorkspaceError(
                    "The protected relationship rows for "
                    f"{relationship.owner.dataset_name} are inconsistent"
                )
            source_links = 0
            source_blanks = 0
            reused = 0
            incoming = 0
            missing = 0
            ambiguous = 0
            related_destination_counts = destination_counts.get(
                relationship.related.model,
                Counter(),
            )
            excluded_owners = set(relationship.owner.omitted_source_row_numbers)
            for row_number, members in enumerate(columns, start=1):
                if row_number in excluded_owners:
                    continue
                if not members:
                    source_blanks += 1
                source_links += len(members)
                for identifier in members:
                    key = related_keys.get(identifier)
                    if not key:
                        missing += 1
                        continue
                    destination_count = related_destination_counts.get(key, 0)
                    if destination_count > 1:
                        ambiguous += 1
                    elif destination_count == 1:
                        reused += 1
                    elif (
                        resolver_origin_for_destination_handling(
                            relationship.related.destination_handling
                        )
                        is ResolverOrigin.TARGET_CATALOG
                    ):
                        missing += 1
                    else:
                        incoming += 1
            results.append(
                DestinationRelationshipMatch(
                    dataset_id=relationship.owner.dataset_id,
                    dataset_name=relationship.owner.dataset_name,
                    model=relationship.owner.model,
                    model_label=relationship.owner.model_label,
                    field_name=relationship.field.name,
                    field_label=relationship.field.label,
                    kind=relationship.field.type,
                    related_dataset_id=relationship.related.dataset_id,
                    related_dataset_name=relationship.related.dataset_name,
                    related_model=relationship.related.model,
                    related_model_label=relationship.related.model_label,
                    related_key_field=relationship.related.key_field,
                    related_key_fields=relationship.related.key_fields,
                    operation=(
                        "set" if relationship.field.type == "many2one" else "replace"
                    ),
                    inverse_field=relationship.inverse_field,
                    source_owner_count=relationship.owner.included_source_row_count,
                    source_link_count=source_links,
                    source_blank_owner_count=source_blanks,
                    destination_reused_link_count=reused,
                    incoming_link_count=incoming,
                    missing_related_record_count=missing,
                    ambiguous_destination_link_count=ambiguous,
                    source_evidence_available=True,
                    required=relationship.field.required,
                )
            )
        return tuple(sorted(results, key=lambda item: (item.model, item.field_name)))


def _validate_restore_destination(
    plan: OdooRestorePlan,
    fields: Mapping[str, FieldMetadata],
) -> None:
    """Reject stale policy metadata before using any restored field scope."""

    required_names = {field.destination.name for field in plan.fields} | {
        provider.field_name for provider in plan.defaults
    }
    expected = {field.name: field for field in plan.destination_fields}
    for name in sorted(required_names):
        current, prior = fields.get(name), expected.get(name)
        if current is None or prior is None or any(
            getattr(current, attribute) != getattr(prior, attribute)
            for attribute in ("type", "required", "readonly", "relation", "selection", "company_dependent", "digits")
        ):
            raise WorkspaceError(f"Destination field {plan.model}.{name} changed; rebuild the restore policies")


def _restore_create_defaults(
    item: _PreparedModel,
    metadata: MetadataSnapshot,
    unresolved: tuple[str, ...],
    decisions: tuple[DestinationCreateFieldDecision, ...],
    values: tuple[DestinationCreateFieldEvidenceValue, ...],
) -> tuple[
    tuple[str, ...],
    tuple[DestinationCreateFieldDecision, ...],
    tuple[DestinationCreateFieldEvidenceValue, ...],
]:
    """Project explicitly reviewed restore defaults into protected providers."""

    plan = item.restore_plan
    if plan is None:
        return unresolved, decisions, values
    model = metadata.models.get(item.model)
    if model is None:
        raise WorkspaceError("The restore destination model is unavailable")
    by_decision = {decision.field_name: decision for decision in decisions}
    by_value = {value.field_name: value for value in values}
    pending = set(unresolved)
    for provider in plan.defaults:
        field = model.fields.get(provider.field_name)
        if field is None or field.type in {"many2one", "many2many", "one2many"}:
            raise WorkspaceError("Restore relationship defaults require a reviewed related-record provider")
        value = provider.value
        if provider.use_odoo_default:
            native = metadata.create_defaults.get(item.model, {})
            prior = next(field for field in plan.destination_fields if field.name == provider.field_name)
            if provider.field_name not in native or native[provider.field_name] != prior.create_default_value:
                raise WorkspaceError("The checked Odoo creation default changed; rebuild the restore review")
            value = prior.create_default_value
        if value is None or not isinstance(value, (bool, int, float, str)):
            raise WorkspaceError("The restore creation default needs a supported explicit scalar value")
        provider_kind = "odoo_default" if provider.use_odoo_default else "fixed_value"
        field_contract_hash = content_hash({
            "model": item.model, "field": field.name, "type": field.type,
            "required": field.required, "readonly": field.readonly,
            "relation": field.relation, "selection": field.selection,
            "restore_policy": plan.content_hash,
        })
        value_hash = content_hash({"field_contract": field_contract_hash, "provider": provider_kind, "value": value})
        by_decision[field.name] = DestinationCreateFieldDecision(
            dataset_id=item.dataset_id, model=item.model, model_label=item.model_label,
            field_name=field.name, field_label=field.label or field.name,
            field_type=field.type, provider_kind=provider_kind, decision_kind="review",
            reason="Use the explicitly reviewed saved-data creation provider",
            field_contract_hash=field_contract_hash, value_hash=value_hash, reviewed=True,
        )
        by_value[field.name] = DestinationCreateFieldEvidenceValue(
            dataset_id=item.dataset_id, model=item.model, field_name=field.name,
            field_type=field.type, value=value, display_value=str(value),
            field_contract_hash=field_contract_hash, value_hash=value_hash,
            field_label=field.label or field.name, provider_kind=provider_kind,
        )
        pending.discard(field.name)
    return (
        tuple(sorted(pending)),
        tuple(sorted(by_decision.values(), key=lambda decision: decision.key)),
        tuple(sorted(by_value.values(), key=lambda value: value.key)),
    )


def _create_field_defaults(
    item: _PreparedModel,
    metadata: MetadataSnapshot,
    compatible_fields: tuple[str, ...],
    records: RecordSnapshot,
    prepared: tuple[_PreparedModel, ...],
) -> tuple[
    tuple[str, ...],
    tuple[DestinationCreateFieldDecision, ...],
    tuple[DestinationCreateFieldEvidenceValue, ...],
]:
    """Find required create inputs absent from the reviewed source projection.

    A target default is accepted automatically only when the shared create
    policy considers it low risk. Other defaults retain a review step.
    """

    model = metadata.models.get(item.model)
    if model is None:
        return (), (), ()
    provided = set(compatible_fields)
    defaults = metadata.create_defaults.get(item.model, {})
    unresolved = set(required_create_hook_inputs(item.model, provided) - provided)
    decisions: list[DestinationCreateFieldDecision] = []
    evidence_values: list[DestinationCreateFieldEvidenceValue] = []
    for field in model.fields.values():
        if not field.required:
            continue
        raw_default = defaults.get(field.name)
        default = (
            raw_default
            if (
                field.name in defaults
                and _usable_create_default(raw_default, field.type)
            )
            else None
        )
        has_default = default is not None
        view = SchemaField(
            name=field.name,
            label=field.label or field.name,
            type=field.type,
            required=field.required,
            readonly=field.readonly,
            relation=field.relation,
            relation_field=field.relation_field,
            selection=field.selection,
            stored=field.stored,
            computed=field.computed,
            related=field.related,
            company_dependent=field.company_dependent,
            create_default_present=has_default,
            create_default_value=default,
        )
        assessment = evaluate_create_field(
            view,
            provided=field.name in provided,
            handling=None,
            target_model=item.model,
            odoo_version=metadata.fingerprint.odoo_version,
        )
        field_contract_hash = content_hash(
            {
                "model": item.model,
                "field": field.name,
                "type": field.type,
                "required": field.required,
                "readonly": field.readonly,
                "relation": field.relation,
                "selection": [list(choice) for choice in field.selection],
                "computed": field.computed,
                "related": field.related,
                "company_dependent": field.company_dependent,
            }
        )
        source_candidates = tuple(
            sorted(
                (
                    (source.name, source.label or source.name)
                    for source in item.source_fields
                    if _compatible_create_source_field(source, field)
                ),
                key=lambda candidate: candidate[0],
            )
        )
        reference_candidates = _create_reference_candidates(
            field,
            prepared,
            records,
        )
        incoming_reference_candidates = _create_incoming_reference_candidates(
            field,
            item,
            prepared,
            records,
        )
        if assessment.coverage is CreateFieldCoverage.DEFAULT_AVAILABLE:
            default_decision = decide_verified_create_default(view)
            reference_candidate = None
            if field.type == "many2one":
                reference_candidate = next(
                    (
                        candidate
                        for candidate in reference_candidates
                        if candidate.odoo_id == default
                    ),
                    None,
                )
            value_hash = content_hash(
                {
                    "model": item.model,
                    "field": field.name,
                    "type": field.type,
                    "value": default,
                    "reference_choice": (
                        reference_candidate.choice_hash
                        if reference_candidate is not None
                        else None
                    ),
                }
            )
            automatic = (
                default_decision.action
                is VerifiedCreateDefaultAction.APPLY_AUTOMATICALLY
            )
            decisions.append(
                DestinationCreateFieldDecision(
                    dataset_id=item.dataset_id,
                    model=item.model,
                    model_label=item.model_label,
                    field_name=field.name,
                    field_label=field.label or field.name,
                    field_type=field.type,
                    provider_kind="odoo_default",
                    decision_kind="automatic" if automatic else "review",
                    reason=default_decision.reason,
                    field_contract_hash=field_contract_hash,
                    value_hash=value_hash,
                    reviewed=automatic,
                    related_model=(
                        reference_candidate.related_model
                        if reference_candidate is not None
                        else field.relation
                    ),
                    related_identity_fields=(
                        reference_candidate.identity_fields
                        if reference_candidate is not None
                        else ()
                    ),
                )
            )
            evidence_values.append(
                DestinationCreateFieldEvidenceValue(
                    dataset_id=item.dataset_id,
                    model=item.model,
                    field_name=field.name,
                    field_type=field.type,
                    value=default,
                    display_value=(
                        reference_candidate.display_value
                        if reference_candidate is not None
                        else (
                            "Current destination default"
                            if field.type == "many2one"
                            else _create_default_display_value(view)
                        )
                    ),
                    field_contract_hash=field_contract_hash,
                    value_hash=value_hash,
                    field_label=field.label or field.name,
                    provider_kind="odoo_default",
                    source_candidates=source_candidates,
                    selection=tuple(
                        sorted(
                            ((str(key), str(label)) for key, label in field.selection),
                            key=lambda choice: choice[0],
                        )
                    ),
                    reference_candidates=reference_candidates,
                    incoming_reference_candidates=(incoming_reference_candidates),
                )
            )
            if not automatic:
                unresolved.add(field.name)
        elif assessment.coverage in {
            CreateFieldCoverage.REQUIRED_VALUE_MISSING,
            CreateFieldCoverage.DEFAULT_UNVERIFIED,
            CreateFieldCoverage.ODOO_MANAGED_INVALID,
        }:
            unresolved.add(field.name)
            evidence_values.append(
                DestinationCreateFieldEvidenceValue(
                    dataset_id=item.dataset_id,
                    model=item.model,
                    field_name=field.name,
                    field_type=field.type,
                    value=None,
                    display_value="",
                    field_contract_hash=field_contract_hash,
                    value_hash=content_hash(
                        {
                            "model": item.model,
                            "field": field.name,
                            "provider": "unresolved",
                        }
                    ),
                    field_label=field.label or field.name,
                    provider_kind="unresolved",
                    source_candidates=source_candidates,
                    selection=tuple(
                        sorted(
                            ((str(key), str(label)) for key, label in field.selection),
                            key=lambda choice: choice[0],
                        )
                    ),
                    reference_candidates=reference_candidates,
                    incoming_reference_candidates=(incoming_reference_candidates),
                )
            )
    return (
        tuple(sorted(unresolved)),
        tuple(sorted(decisions, key=lambda current: current.key)),
        tuple(sorted(evidence_values, key=lambda current: current.key)),
    )


def _compatible_create_source_field(
    source: SchemaField,
    destination: object,
) -> bool:
    """Return a conservative captured-source candidate for one create field."""

    if getattr(destination, "type", "") not in {
        "boolean",
        "char",
        "date",
        "datetime",
        "float",
        "html",
        "integer",
        "monetary",
        "selection",
        "text",
    }:
        return False
    if source.type != getattr(destination, "type", ""):
        return False
    if source.type == "selection":
        source_codes = {str(key) for key, _label in source.selection}
        destination_codes = {
            str(key) for key, _label in getattr(destination, "selection", ())
        }
        return bool(source_codes) and source_codes.issubset(destination_codes)
    return True


def _create_reference_candidates(
    field: object,
    prepared: tuple[_PreparedModel, ...],
    records: RecordSnapshot,
) -> tuple[DestinationCreateReferenceCandidate, ...]:
    if getattr(field, "type", "") != "many2one":
        return ()
    related_model = getattr(field, "relation", None)
    related = next(
        (item for item in prepared if item.model == related_model),
        None,
    )
    if related is None:
        return ()
    target_rows = records.records.get(related.model, ())
    identities = [
        record_identity(row.values, related.key_fields) for row in target_rows
    ]
    counts = Counter(identity for identity in identities if identity)
    candidates = []
    for row, portable_identity_value in zip(target_rows, identities, strict=True):
        if not portable_identity_value or counts[portable_identity_value] != 1:
            continue
        identity = portable_components(
            tuple(row.values.get(name) for name in related.key_fields)
        )
        if len(identity) != len(related.key_fields):
            continue
        binding_hash = target_record_binding_hash(related.model, row.odoo_id)
        candidates.append(
            DestinationCreateReferenceCandidate(
                choice_hash=content_hash(
                    {
                        "model": related.model,
                        "identity_fields": related.key_fields,
                        "identity": identity,
                        "target_binding": binding_hash,
                    }
                ),
                related_model=related.model,
                identity_fields=related.key_fields,
                identity=identity,
                display_value=" + ".join(str(value) for value in identity),
                odoo_id=row.odoo_id,
                target_binding_hash=binding_hash,
            )
        )
    return tuple(sorted(candidates, key=lambda candidate: candidate.choice_hash))


def _create_incoming_reference_candidates(
    field: object,
    owner: _PreparedModel,
    prepared: tuple[_PreparedModel, ...],
    records: RecordSnapshot,
) -> tuple[DestinationCreateIncomingReferenceCandidate, ...]:
    """Offer unique source records from another selected related dataset."""

    if getattr(field, "type", "") != "many2one":
        return ()
    related_model = getattr(field, "relation", None)
    related = next(
        (
            item
            for item in prepared
            if item.model == related_model and item.dataset_id != owner.dataset_id
        ),
        None,
    )
    if related is None:
        return ()
    target_by_identity: dict[str, list[int]] = {
        portable_identity(identity): [] for identity in related.source_identity_values
    }
    for row in records.records.get(related.model, ()):
        identity = _prepared_record_identity(related, row)
        if identity in target_by_identity:
            target_by_identity[identity].append(row.odoo_id)
    candidates = []
    for identity in related.source_identity_values:
        portable_key = portable_identity(identity)
        target_ids = target_by_identity.get(portable_key, ())
        if len(target_ids) > 1:
            continue
        binding_hash = (
            target_record_binding_hash(related.model, target_ids[0])
            if target_ids
            else ""
        )
        requires_create = not target_ids
        candidates.append(
            DestinationCreateIncomingReferenceCandidate(
                choice_hash=content_hash(
                    {
                        "source_dataset": related.dataset_id,
                        "model": related.model,
                        "identity_fields": related.key_fields,
                        "identity": identity,
                        "requires_create": requires_create,
                        "target_binding": binding_hash,
                    }
                ),
                source_dataset_id=related.dataset_id,
                source_dataset_name=related.dataset_name,
                related_model=related.model,
                identity_fields=related.key_fields,
                identity=identity,
                display_value=" + ".join(str(value) for value in identity),
                requires_create=requires_create,
                target_binding_hash=binding_hash,
            )
        )
    return tuple(sorted(candidates, key=lambda candidate: candidate.choice_hash))


def _create_default_display_value(field: SchemaField) -> str:
    value = field.create_default_value
    if field.type == "selection":
        label = next(
            (
                str(choice_label)
                for code, choice_label in field.selection
                if str(code) == str(value)
            ),
            str(value),
        )
        return f"{label} ({value})"
    if field.type == "boolean":
        return "Yes" if value else "No"
    return str(value)


def _usable_create_default(
    value: object,
    field_type: str,
) -> TypeGuard[bool | int | float | str]:
    if value is None:
        return False
    if field_type == "boolean":
        return isinstance(value, bool)
    if field_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if field_type in {"float", "monetary"}:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        try:
            return isfinite(value)
        except OverflowError:
            return False
    if field_type == "many2one":
        return isinstance(value, int) and not isinstance(value, bool) and value > 0
    if field_type in {"char", "text", "selection", "date", "datetime", "html"}:
        return isinstance(value, str) and bool(value.strip())
    return False


def _prepare_relationships(
    prepared: tuple[_PreparedModel, ...],
    source_schema: MatchingSourceSchema,
    relationship_scope: OdooRelationshipScope | None,
) -> tuple[_PreparedRelationship, ...]:
    """Normalize many2one/many2many and inverse one2many metadata."""

    by_model = {item.model: item for item in prepared}
    schema_by_model = {item.name: item for item in source_schema.models}
    decisions = {item.identity: item for item in relationship_scope.decisions} if relationship_scope is not None else None
    result: list[_PreparedRelationship] = []
    for owner in prepared:
        for field in owner.source_fields:
            if field.type not in {"many2one", "many2many"}:
                continue
            related = by_model.get(field.relation or "")
            if related is None:
                continue
            approved, inverse_field = _reviewed_relationship(owner.model, field, schema_by_model, decisions)
            if not approved:
                continue
            result.append(
                _PreparedRelationship(
                    owner=owner,
                    field=field,
                    related=related,
                    inverse_field=inverse_field,
                )
            )
    return tuple(sorted(result, key=lambda item: (item.owner.model, item.field.name)))


def _ordered_origin_ids(
    batches: tuple[OdooOriginBatch, ...],
    *,
    expected_rows: int,
    dataset_name: str,
) -> tuple[int, ...]:
    identifiers: list[int] = []
    expected_ordinal = 1
    for batch in sorted(batches, key=lambda item: item.first_row_ordinal):
        if batch.first_row_ordinal != expected_ordinal:
            raise WorkspaceError(
                f"The protected source order for {dataset_name} is inconsistent"
            )
        identifiers.extend(batch.odoo_ids)
        expected_ordinal += batch.row_count
    if len(identifiers) != expected_rows or len(set(identifiers)) != len(identifiers):
        raise WorkspaceError(
            f"The protected source identifiers for {dataset_name} are inconsistent"
        )
    return tuple(identifiers)


def _ordered_relationship_values(
    batches: tuple[OdooOriginBatch, ...],
    relationship: _PreparedRelationship,
) -> tuple[tuple[int, ...], ...] | None:
    rows: list[tuple[int, ...]] = []
    expected_ordinal = 1
    for batch in sorted(batches, key=lambda item: item.first_row_ordinal):
        if batch.first_row_ordinal != expected_ordinal:
            raise WorkspaceError(
                "The protected relationship order for "
                f"{relationship.owner.dataset_name} is inconsistent"
            )
        column = next(
            (
                item
                for item in batch.relationships
                if item.field_name == relationship.field.name
            ),
            None,
        )
        if column is None:
            return None
        if (
            column.kind != relationship.field.type
            or column.relation_model != relationship.related.model
        ):
            raise WorkspaceError(
                f"The protected relationship contract for {relationship.field.label} changed"
            )
        rows.extend(column.values)
        expected_ordinal += batch.row_count
    return tuple(rows)


def _unavailable_relationship_result(
    relationship: _PreparedRelationship,
) -> DestinationRelationshipMatch:
    return DestinationRelationshipMatch(
        dataset_id=relationship.owner.dataset_id,
        dataset_name=relationship.owner.dataset_name,
        model=relationship.owner.model,
        model_label=relationship.owner.model_label,
        field_name=relationship.field.name,
        field_label=relationship.field.label,
        kind=relationship.field.type,
        related_dataset_id=relationship.related.dataset_id,
        related_dataset_name=relationship.related.dataset_name,
        related_model=relationship.related.model,
        related_model_label=relationship.related.model_label,
        related_key_field=relationship.related.key_field,
        related_key_fields=relationship.related.key_fields,
        operation="set" if relationship.field.type == "many2one" else "replace",
        inverse_field=relationship.inverse_field,
        source_owner_count=0,
        source_link_count=0,
        source_blank_owner_count=0,
        destination_reused_link_count=0,
        incoming_link_count=0,
        missing_related_record_count=0,
        ambiguous_destination_link_count=0,
        source_evidence_available=False,
        required=relationship.field.required,
    )


def destination_match_key_candidates(
    selection: SourceDatasetSet,
    source_schema: MatchingSourceSchema,
) -> dict[str, tuple[tuple[str, str, str], ...]]:
    """Return dataset -> (stable key, technical field, label) choices."""

    models = {item.name: item for item in source_schema.models}
    result: dict[str, tuple[tuple[str, str, str], ...]] = {}
    for dataset in selection.datasets:
        if not isinstance(dataset.source, OdooSourceBinding):
            result[dataset.dataset_id] = ()
            continue
        model = models.get(dataset.source.model)
        fields = {item.name: item for item in model.fields} if model else {}
        choices = []
        for column in dataset.columns:
            field = fields.get(column.source_name)
            if field is not None and field.type in _TEXT_KEY_TYPES | {"integer"}:
                choices.append((column.stable_key, field.name, field.label))
        result[dataset.dataset_id] = tuple(
            sorted(
                choices,
                key=lambda choice: (
                    _key_rank(choice[1]),
                    choice[2].casefold(),
                    choice[1],
                ),
            )
        )
    return result


def destination_match_scope_candidates(
    selection: SourceDatasetSet, source_schema: MatchingSourceSchema,
    relationship_scope: OdooRelationshipScope | None = None,
) -> dict[str, tuple[tuple[str, str], ...]]:
    """Offer captured direct scopes and metadata-qualified recursive parents."""

    selected = {item.source.model for item in selection.datasets if isinstance(item.source, OdooSourceBinding)}
    models = {item.name: item for item in source_schema.models}
    decisions = {item.identity: item for item in relationship_scope.decisions} if relationship_scope is not None else None
    implicit_leaf_exclusions = _closed_implicit_leaf_relationships(models, relationship_scope)
    result: dict[str, tuple[tuple[str, str], ...]] = {}
    for dataset in selection.datasets:
        model = models.get(dataset.source.model) if isinstance(dataset.source, OdooSourceBinding) else None
        if model is None:
            result[dataset.dataset_id] = ()
            continue
        model_name = model.name
        candidates: list[tuple[str, str]] = []
        for field in model.fields:
            if field.type != "many2one" or field.stored is not True or field.related is True:
                continue
            if field.relation == model_name:
                if field.required or field.searchable is not True or field.exportable is not True or field.company_dependent is not False:
                    continue
            elif field.readonly or not is_transferable_relationship_field(field, selected):
                continue
            if not _reviewed_relationship(
                model_name, field, models, decisions, implicit_leaf_exclusions,
            )[0]:
                continue
            candidates.append((field.name, field.label))
        result[dataset.dataset_id] = tuple(sorted(candidates))
    return result


def destination_governed_key_choices(
    selection: SourceDatasetSet,
    source_schema: MatchingSourceSchema,
) -> dict[str, DestinationGovernedKeyChoice]:
    """Project mandatory identity profiles through the captured fields."""

    models = {item.name: item for item in source_schema.models}
    problems = selected_governed_transfer_problems(selection, source_schema)
    governed: dict[str, DestinationGovernedKeyChoice] = {}
    for dataset in selection.datasets:
        if not isinstance(dataset.source, OdooSourceBinding) or dataset.dataset_id in problems:
            continue
        model = models.get(dataset.source.model)
        if model is None:
            continue
        policy = governed_transfer_identity(model, odoo_version=source_schema.odoo_version)
        if policy is None or policy.problem is not None:
            continue
        fields = {field.name: field for field in model.fields}
        columns = {column.source_name: column.stable_key for column in dataset.columns}
        comparison_fields = (policy.comparison_field,) if policy.comparison_field else policy.key_fields
        governed[dataset.dataset_id] = DestinationGovernedKeyChoice(
            dataset_id=dataset.dataset_id,
            source_column_keys=tuple(columns[name] for name in comparison_fields),
            key_fields=comparison_fields,
            title=policy.title,
            reason=policy.reason,
            warning=policy.warning,
            components=tuple(
                DestinationGovernedIdentityComponent(name, fields[name].label, scope=name in policy.scope_fields)
                for name in (*policy.key_fields, *policy.scope_fields)
            ),
            comparison_label=" + ".join(fields[name].label for name in comparison_fields),
            comparison_field=comparison_fields[0],
            relationship_scoped=bool(policy.scope_fields),
            hierarchical_identity=policy.hierarchy_spec is not None,
            hierarchy_spec=policy.hierarchy_spec,
        )
    return governed


def _key_rank(field_name: str) -> int:
    preferred = {
        "default_code": 0,
        "x_external_code": 1,
        "ref": 2,
        "name": 3,
    }
    return preferred.get(field_name, 10)


def _destination_key_binding_hash(
    item: _PreparedModel,
    target_rows,
) -> str:
    """Bind every source key to zero, one, or several destination records.

    Business-key values and numeric Odoo identifiers exist only while this
    one-way digest is calculated. The persisted match plan receives the digest
    and cannot disclose either input.
    """

    bindings: dict[str, list[str]] = {value: [] for value in sorted(item.source_counts)}
    for row in target_rows:
        value = _prepared_record_identity(item, row)
        if value in bindings:
            bindings[value].append(target_record_binding_hash(item.model, row.odoo_id))
    return content_hash(
        {
            "model": item.model,
            "key_field": item.key_field,
            **({"scope_fields": item.scope_fields, "scope_dataset_ids": item.scope_dataset_ids} if item.scope_fields else {}),
            **({"key_fields": item.key_fields} if len(item.key_fields) > 1 else {}),
            "classifications": [
                {
                    "key": value,
                    "target_bindings": sorted(bindings[value]),
                }
                for value in sorted(bindings)
            ],
        }
    )
