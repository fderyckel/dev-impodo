"""Protected row-link obligations before the shared execution-row compiler.

Dataset-level relationship semantics come exclusively from the canonical
compiler. Exact context origins identify prospective provider rows; they do
not create portable relationship intents, approve a field write, or authorize
an execution schedule. The shared row compiler must still do that work.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from sys import getsizeof

from impodo.application.data_version.company_group_operation_evidence import (
    CompanyOperationContextEvidence,
    CompanyOperationContextRow,
    CompanyOperationGroupEvidence,
)
from impodo.domain.mapping.contracts import (
    IdentityNullPolicy,
    RelationshipResolver,
    ResolverOrigin,
)
from impodo.domain.odoo.company_group_identity import CompanyContextIdentityStatus
from impodo.domain.odoo.company_group_review_decisions import CompanyLogicalReviewStatus
from impodo.domain.odoo_provenance import OdooRelationshipOriginColumn
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.relationship_dependencies import (
    DatasetDependencyEdge,
    DependencySource,
    DependencyStrength,
    extract_dataset_dependency_edges,
)
from impodo.domain.workspace.destination_matching import (
    DESTINATION_CREATE_ONLY_HANDLINGS,
)
from impodo.domain.workspace.odoo_relationship_compilation import (
    OdooRelationshipCompilationError,
    compile_odoo_relationship_datasets,
)


class CompanyOperationBlockerIssue(StrEnum):
    """Why a prospective operation needs more review or row compilation."""

    LOGICAL_REVIEW_BLOCKED = "LOGICAL_REVIEW_BLOCKED"
    CONTEXT_ORDER_BLOCKED = "CONTEXT_ORDER_BLOCKED"
    DEPENDENCY_COMPILATION_REQUIRED = "DEPENDENCY_COMPILATION_REQUIRED"
    RELATIONSHIP_COMPILATION_UNAVAILABLE = "RELATIONSHIP_COMPILATION_UNAVAILABLE"
    RELATIONSHIP_ORIGIN_UNAVAILABLE = "RELATIONSHIP_ORIGIN_UNAVAILABLE"
    REQUIRED_RELATIONSHIP_BLANK = "REQUIRED_RELATIONSHIP_BLANK"
    PROVIDER_NOT_OBSERVED = "PROVIDER_NOT_OBSERVED"
    PROVIDER_LOGICALLY_BLOCKED = "PROVIDER_LOGICALLY_BLOCKED"
    CREATE_PROVIDER_NOT_QUALIFIED = "CREATE_PROVIDER_NOT_QUALIFIED"
    REVIEWED_CREATE_PROVIDER_REQUIRES_COMPILATION = (
        "REVIEWED_CREATE_PROVIDER_REQUIRES_COMPILATION"
    )


@dataclass(frozen=True, slots=True, repr=False)
class CompanyOperationBlocker:
    """An operation, context or field limitation, never an executable action."""

    issue: CompanyOperationBlockerIssue
    owner_key: str | None = None
    source_context_hash: str | None = None
    field_name: str | None = None

    def __repr__(self) -> str:
        return "<CompanyOperationBlocker protected>"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyOperationDependencyObligation:
    """Checked source links to logical providers in one exact singleton view.

    The retained provider keys refer to group logical origins, not native IDs.
    ``strength`` is the canonical incoming edge strength, absent for an
    existing-only catalog check. Context deferral is evidence from the shared
    dataset scheduler, not authority to defer a future logical operation.
    """

    owner_key: str
    source_context_hash: str
    field_name: str
    provider_dataset_id: str
    source: DependencySource
    strength: DependencyStrength | None
    deferred_by_context_order: bool
    provider_create_owner_keys: tuple[str, ...]
    matched_provider_keys: tuple[str, ...]
    blocked_provider_keys: tuple[str, ...]
    unobserved_member_count: int
    origin_available: bool

    def __repr__(self) -> str:
        return "<CompanyOperationDependencyObligation protected>"


@dataclass(frozen=True, slots=True, repr=False)
class _Requirement:
    field_name: str
    provider_dataset_id: str
    provider_model: str
    kind: str
    source: DependencySource
    required: bool
    strength: DependencyStrength | None
    deferred_by_context_order: bool


class _ObligationCollector:
    """Bound added in-memory evidence using the accepted version's byte ceiling."""

    def __init__(self, maximum_bytes: int) -> None:
        self.maximum_bytes = maximum_bytes
        self.size = 0
        self.obligations: list[CompanyOperationDependencyObligation] = []
        self.blockers: list[CompanyOperationBlocker] = []

    def add_blocker(self, blocker: CompanyOperationBlocker) -> None:
        self._charge(getsizeof(blocker) + 2 * getsizeof(None))
        self.blockers.append(blocker)

    def add_obligation(self, obligation: CompanyOperationDependencyObligation) -> None:
        self._charge(
            getsizeof(obligation)
            + 2 * getsizeof(None)
            + sum(
                getsizeof(values)
                for values in (
                    obligation.provider_create_owner_keys,
                    obligation.matched_provider_keys,
                    obligation.blocked_provider_keys,
                )
            )
        )
        self.obligations.append(obligation)

    def _charge(self, size: int) -> None:
        self.size += size
        if self.size > self.maximum_bytes:
            raise MigrationFoundationError(
                "Company operation dependencies exceed the bounded evidence size; reduce the selected scope"
            )


def collect_company_dependency_obligations(
    evidence: CompanyOperationGroupEvidence,
    *,
    odoo_major: int,
    cancellation: CancellationProbe | None = None,
) -> tuple[
    tuple[CompanyOperationDependencyObligation, ...],
    tuple[CompanyOperationBlocker, ...],
]:
    """Retain exact source-link prerequisites without declaring a row schedule."""
    policy = odoo_source_policy(odoo_major)
    if policy is None:
        raise MigrationFoundationError("Company operation source policy is unavailable")
    collector = _ObligationCollector(policy.max_snapshot_bytes)
    for context in evidence.contexts:
        require_not_cancelled(cancellation)
        _collect_context(context, collector, cancellation)
    return tuple(collector.obligations), tuple(collector.blockers)


def _collect_context(
    context: CompanyOperationContextEvidence,
    collector: _ObligationCollector,
    cancellation: CancellationProbe | None,
) -> None:
    context_hash = context.source.context_hash
    if not context.order.ready:
        collector.add_blocker(
            CompanyOperationBlocker(
                CompanyOperationBlockerIssue.CONTEXT_ORDER_BLOCKED,
                source_context_hash=context_hash,
            )
        )
    try:
        requirements = _context_requirements(context)
    except OdooRelationshipCompilationError:
        collector.add_blocker(
            CompanyOperationBlocker(
                CompanyOperationBlockerIssue.RELATIONSHIP_COMPILATION_UNAVAILABLE,
                source_context_hash=context_hash,
            )
        )
        return
    for dataset, items in requirements.items():
        last_batch = None
        columns: dict[str, OdooRelationshipOriginColumn] = {}
        for row in context.rows[dataset].values():
            require_not_cancelled(cancellation)
            if (
                row.logical.decision.status
                is not CompanyLogicalReviewStatus.CREATE_CANDIDATE
            ):
                # Scalar-only update intentions do not approve any relationship
                # mutation. Do not schedule unrelated links on matched records.
                continue
            if row.batch is not last_batch:
                last_batch = row.batch
                columns = {
                    column.field_name: column for column in last_batch.relationships
                }
            for requirement in items:
                require_not_cancelled(cancellation)
                _collect_requirement(
                    context,
                    row,
                    columns.get(requirement.field_name),
                    requirement,
                    collector,
                    cancellation,
                )
    _reviewed_create_providers(context, collector, cancellation)


def _context_requirements(
    context: CompanyOperationContextEvidence,
) -> dict[str, tuple[_Requirement, ...]]:
    plan = context.match.plan
    compiled = compile_odoo_relationship_datasets(
        plan, relationship_scope=context.source.relationship_scope
    )
    models = {item.dataset_id: item for item in plan.model_matches}
    dataset_by_model = {item.model: item.dataset_id for item in plan.model_matches}
    canonical_edges = {
        (edge.owner_dataset, edge.target_field, edge.source): edge
        for edge in extract_dataset_dependency_edges(compiled)
    }
    deferred = (
        {
            (item.owner_dataset_id, item.field_name, item.dependency_dataset_id)
            for item in context.order.order.dependencies
            if item.deferred
        }
        if context.order.order is not None
        else set()
    )
    result = {}
    for dataset in compiled:
        owner = models[dataset.dataset_id]
        requirements = []
        for source, components in (
            (DependencySource.TARGET_IDENTITY, dataset.target_identity),
            (DependencySource.TARGET_SCOPE, dataset.target_scope),
        ):
            for component in components:
                resolver = component.resolver
                if resolver is None:
                    continue
                if len(component.target_fields) != 1:
                    raise OdooRelationshipCompilationError(
                        "Company relationship identity projection is unsupported"
                    )
                requirements.append(
                    _requirement(
                        dataset.dataset_id,
                        component.target_fields[0],
                        resolver,
                        "many2one",
                        source,
                        component.null_policy
                        is not IdentityNullPolicy.OPTIONAL_SCOPE_NULL,
                        dataset_by_model,
                        canonical_edges,
                        deferred,
                    )
                )
        for relationship in dataset.relationships:
            if (
                owner.destination_handling in DESTINATION_CREATE_ONLY_HANDLINGS
                and relationship.target_field
                not in owner.minimum_create_relationship_fields
            ):
                continue
            requirements.append(
                _requirement(
                    dataset.dataset_id,
                    relationship.target_field,
                    relationship.resolver,
                    relationship.kind,
                    DependencySource.RELATIONSHIP,
                    relationship.required,
                    dataset_by_model,
                    canonical_edges,
                    deferred,
                )
            )
        result[dataset.dataset_id] = tuple(requirements)
    return result


def _requirement(
    owner: str,
    field_name: str,
    resolver: RelationshipResolver,
    kind: str,
    source: DependencySource,
    required: bool,
    datasets: Mapping[str, str],
    edges: Mapping[tuple[str, str, DependencySource], DatasetDependencyEdge],
    deferred: set[tuple[str, str, str]],
) -> _Requirement:
    related_model = resolver.model
    provider = datasets.get(related_model or "")
    edge = edges.get((owner, field_name, source))
    if (
        provider is None
        or related_model is None
        or resolver.origin
        not in (ResolverOrigin.TARGET_CATALOG, ResolverOrigin.TARGET_THEN_DATASET)
        or (
            resolver.origin is ResolverOrigin.TARGET_THEN_DATASET
            and (
                edge is None
                or edge.dependency_dataset != provider
                or resolver.dataset_id != provider
            )
        )
        or (resolver.origin is ResolverOrigin.TARGET_CATALOG and edge is not None)
        or kind not in ("many2one", "many2many")
    ):
        raise OdooRelationshipCompilationError(
            "Company relationship dependency projection is unavailable"
        )
    return _Requirement(
        field_name,
        provider,
        related_model,
        kind,
        source,
        required,
        edge.strength if edge is not None else None,
        (owner, field_name, provider) in deferred
        and source is DependencySource.RELATIONSHIP,
    )


def _collect_requirement(
    context: CompanyOperationContextEvidence,
    owner: CompanyOperationContextRow,
    column: OdooRelationshipOriginColumn | None,
    requirement: _Requirement,
    collector: _ObligationCollector,
    cancellation: CancellationProbe | None,
) -> None:
    context_hash = context.source.context_hash
    key = owner.logical.logical_key
    codes = set()
    available = (
        column is not None
        and column.relation_model == requirement.provider_model
        and column.kind == requirement.kind
    )
    incoming, matched, blocked = [], [], []
    unobserved = 0
    if not available or column is None:
        codes.add(CompanyOperationBlockerIssue.RELATIONSHIP_ORIGIN_UNAVAILABLE)
    else:
        members = column.values[owner.offset]
        if not members and requirement.required:
            codes.add(CompanyOperationBlockerIssue.REQUIRED_RELATIONSHIP_BLANK)
        for ident in members:
            require_not_cancelled(cancellation)
            provider = context.rows[requirement.provider_dataset_id].get(ident)
            if provider is None:
                # Absence in this singleton is not proof of broad absence. Do
                # not fall back to another company or a bare Odoo record ID.
                unobserved += 1
                codes.add(CompanyOperationBlockerIssue.PROVIDER_NOT_OBSERVED)
            elif provider.logical.decision.status is CompanyLogicalReviewStatus.BLOCKED:
                blocked.append(provider.logical.logical_key)
                codes.add(CompanyOperationBlockerIssue.PROVIDER_LOGICALLY_BLOCKED)
            elif provider.decision.status is CompanyContextIdentityStatus.MATCHED:
                matched.append(provider.logical.logical_key)
            elif (
                provider.decision.status is CompanyContextIdentityStatus.MISSING
                and provider.logical.decision.status
                is CompanyLogicalReviewStatus.CREATE_CANDIDATE
                and requirement.strength is not None
            ):
                incoming.append(provider.logical.logical_key)
            else:
                blocked.append(provider.logical.logical_key)
                codes.add(CompanyOperationBlockerIssue.CREATE_PROVIDER_NOT_QUALIFIED)
    collector.add_obligation(
        CompanyOperationDependencyObligation(
            key,
            context_hash,
            requirement.field_name,
            requirement.provider_dataset_id,
            requirement.source,
            requirement.strength,
            requirement.deferred_by_context_order,
            tuple(incoming),
            tuple(matched),
            tuple(blocked),
            unobserved,
            available,
        )
    )
    for code in sorted(codes):
        collector.add_blocker(
            CompanyOperationBlocker(code, key, context_hash, requirement.field_name)
        )


def _reviewed_create_providers(
    context: CompanyOperationContextEvidence,
    collector: _ObligationCollector,
    cancellation: CancellationProbe | None,
) -> None:
    for decision in context.match.plan.create_field_decisions:
        if decision.provider_kind != "incoming_reference" or not decision.reviewed:
            continue
        # An explicitly reviewed provider may be a supplied value rather than
        # a captured origin relationship. The row compiler must resolve its
        # portable key; do not substitute a source record ID or counts here.
        for row in context.rows[decision.dataset_id].values():
            require_not_cancelled(cancellation)
            if (
                row.logical.decision.status
                is CompanyLogicalReviewStatus.CREATE_CANDIDATE
            ):
                collector.add_blocker(
                    CompanyOperationBlocker(
                        CompanyOperationBlockerIssue.REVIEWED_CREATE_PROVIDER_REQUIRES_COMPILATION,
                        row.logical.logical_key,
                        context.source.context_hash,
                        decision.field_name,
                    )
                )
