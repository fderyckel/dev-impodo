"""Fence protected logical operation ownership against exact checked row evidence."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInput,
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyContextMatchEvidence,
    CompanyGroupIdentityCandidate,
)
from impodo.application.data_version.company_group_order_review import (
    CompanyContextOrderCandidate,
    build_company_group_order_candidate,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewCandidate,
    CompanyGroupReviewChoice,
    build_company_group_review_candidate,
)
from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityDecision,
    CompanyLogicalIdentityDecision,
)
from impodo.domain.odoo.company_group_review_decisions import (
    CompanyLogicalReviewDecision,
)
from impodo.domain.odoo.company_projection_mapping import (
    CompanyMappedProjectionContext,
    CompanyProjectionMapping,
)
from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationFoundationError, require_hash
from impodo.domain.serialization import content_hash
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationModelIdentityEvidence,
    protected_matching_origins_hash,
)


@dataclass(frozen=True, slots=True, repr=False)
class CompanyOperationLogicalRow:
    """One original row and its rechecked, non-executable logical decision."""

    logical_key: str
    identity: CompanyLogicalIdentityDecision
    decision: CompanyLogicalReviewDecision


@dataclass(frozen=True, slots=True, repr=False)
class CompanyOperationContextRow:
    """One exact context row; relation values stay in protected columnar pages."""

    logical: CompanyOperationLogicalRow
    decision: CompanyContextIdentityDecision
    batch: OdooOriginBatch
    offset: int


@dataclass(frozen=True, slots=True, repr=False)
class CompanyOperationContextEvidence:
    """Checked context plan plus bounded protected origin indexes by dataset."""

    source: CompanyContextMatchingInput
    match: CompanyContextMatchEvidence
    order: CompanyContextOrderCandidate
    rows: Mapping[str, Mapping[int, CompanyOperationContextRow]]


@dataclass(frozen=True, slots=True, repr=False)
class CompanyOperationGroupEvidence:
    """Local-only logical and context evidence; no ordinary workspace authority."""

    models: tuple[tuple[str, tuple[CompanyOperationLogicalRow, ...]], ...]
    contexts: tuple[CompanyOperationContextEvidence, ...]


def require_company_operation_evidence(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    *,
    cancellation: CancellationProbe | None = None,
) -> CompanyOperationGroupEvidence:
    """Verify exact origin identities and review dispositions without rereading data."""
    require_not_cancelled(cancellation)
    policies = _require_group_bindings(inputs, mapping, identity, review, matches)
    _rebuild_review(inputs, mapping, identity, review, matches, cancellation)
    models = _logical_rows(inputs, identity, review, policies, cancellation)
    index = {
        dataset: {item.identity.origin.record_id: item for item in rows}
        for dataset, rows in models
    }
    expected: dict[tuple[str, str], set[int]] = defaultdict(set)
    for dataset, rows in models:
        for item in rows:
            for decision in item.identity.decisions:
                expected[(dataset, decision.context_hash)].add(
                    item.identity.origin.record_id
                )
    contexts = []
    model_names = tuple(
        sorted(model.manifest.model for model in inputs.projection.models)
    )
    for context, match, order in zip(
        mapping.contexts, matches, review.order.contexts, strict=True
    ):
        require_not_cancelled(cancellation)
        source = inputs.context_for(context.source.context_hash)
        context.require_read_identity(match.read_identity, model_names)
        context.require_read_identity(
            match.final_read_identity, model_names, previous=match.read_identity
        )
        _require_context_bindings(source, context, match, order, index)
        local_rows = {}
        evidence = {item.dataset_id: item for item in match.evidence.models}
        for dataset, dataset_index in index.items():
            local_rows[dataset] = _context_rows(
                context.source.context_hash,
                dataset_index,
                source.source_origins[dataset],
                evidence[dataset],
                expected[(dataset, context.source.context_hash)],
                cancellation,
            )
        contexts.append(
            CompanyOperationContextEvidence(source, match, order, local_rows)
        )
    require_not_cancelled(cancellation)
    return CompanyOperationGroupEvidence(models, tuple(contexts))


def _require_group_bindings(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
) -> dict[str, str]:
    expected_contexts = tuple(item.source.context_hash for item in mapping.contexts)
    actual_hashes = tuple(
        (match.source_context_hash, match.plan.content_hash) for match in matches
    )
    expected_datasets = tuple(
        model.manifest.dataset_id for model in inputs.projection.models
    )
    if (
        review.projection_hash != identity.projection_hash
        or identity.projection_hash != inputs.projection.receipt.content_hash
        or review.mapping_hash != identity.mapping_hash
        or identity.mapping_hash != mapping.content_hash
        or review.order.projection_hash != identity.projection_hash
        or review.order.mapping_hash != mapping.content_hash
        or not actual_hashes
        or tuple(key for key, _ in actual_hashes) != expected_contexts
        or actual_hashes != identity.context_plan_hashes
        or actual_hashes != review.context_plan_hashes
        or actual_hashes
        != tuple(
            (item.source_context_hash, item.destination_match_plan_hash)
            for item in review.order.contexts
        )
        or tuple(item.context_hash for item in inputs.contexts) != expected_contexts
        or tuple(dataset for dataset, _ in identity.models) != expected_datasets
        or tuple(dataset for dataset, _ in identity.review_models) != expected_datasets
        or tuple(dataset for dataset, _ in review.models) != expected_datasets
        or len(set(expected_datasets)) != len(expected_datasets)
    ):
        raise MigrationFoundationError("Company operation review binding changed")
    require_hash(review.content_hash, "company_group_review_hash")
    policies = {
        item.dataset_id: item.destination_handling
        for item in matches[0].plan.model_matches
    }
    model_by_dataset = {
        item.manifest.dataset_id: item.manifest.model
        for item in inputs.projection.models
    }
    for model in inputs.projection.models:
        mapping.require_model(model)
    for match in matches:
        current = {
            item.dataset_id: item.destination_handling
            for item in match.plan.model_matches
        }
        if (
            current != policies
            or set(current) != set(expected_datasets)
            or {item.dataset_id: item.model for item in match.plan.model_matches}
            != model_by_dataset
            or len(match.plan.model_matches) != len(expected_datasets)
        ):
            raise MigrationFoundationError("Company operation model handling changed")
    return policies


def _logical_rows(
    inputs: CompanyContextMatchingInputs,
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    policies: Mapping[str, str],
    cancellation: CancellationProbe | None,
) -> tuple[tuple[str, tuple[CompanyOperationLogicalRow, ...]], ...]:
    results = []
    for model, (_, identities), (_, comparisons), (dataset, decisions) in zip(
        inputs.projection.models,
        identity.models,
        identity.review_models,
        review.models,
        strict=True,
    ):
        if (
            not len(identities)
            == len(comparisons)
            == len(decisions)
            == model.manifest.row_count
        ):
            raise MigrationFoundationError(
                "Company operation logical row coverage changed"
            )
        rows = []
        seen = set()
        for ordinal, (item, comparison, decision) in enumerate(
            zip(identities, comparisons, decisions, strict=True), 1
        ):
            require_not_cancelled(cancellation)
            if (
                item.origin.model != model
                or item.origin.row_ordinal != ordinal
                or item.origin.record_id in seen
                or comparison.identity != item
                or decision.origin != item.origin
                or decision.destination_handling != policies[dataset]
            ):
                raise MigrationFoundationError("Company operation logical row changed")
            seen.add(item.origin.record_id)
            logical_key = content_hash(
                (1, identity.projection_hash, identity.mapping_hash, dataset, ordinal)
            )
            rows.append(CompanyOperationLogicalRow(logical_key, item, decision))
        results.append((dataset, tuple(rows)))
    return tuple(results)


def _rebuild_review(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    cancellation: CancellationProbe | None,
) -> None:
    """Reuse each exact protected choice and the original order/review builders."""
    order = build_company_group_order_candidate(
        inputs,
        mapping,
        identity,
        matches,
        cancellation=cancellation,
    )
    if order != review.order:
        raise MigrationFoundationError("Company operation dependency order changed")
    choices = []
    for dataset, rows in review.models:
        for row in rows:
            require_not_cancelled(cancellation)
            selected = row.keep_choices
            if selected.keep_effect_keys or selected.keep_membership:
                choices.append(
                    CompanyGroupReviewChoice(dataset, row.origin.row_ordinal, selected)
                )
    rebuilt = build_company_group_review_candidate(
        identity,
        matches,
        order,
        choices=tuple(choices),
        cancellation=cancellation,
    )
    if rebuilt != review:
        raise MigrationFoundationError("Company operation review decision changed")


def _require_context_bindings(
    source: CompanyContextMatchingInput,
    context: CompanyMappedProjectionContext,
    match: CompanyContextMatchEvidence,
    order: CompanyContextOrderCandidate,
    index: Mapping[str, Mapping[int, CompanyOperationLogicalRow]],
) -> None:
    plan = match.plan
    evidence = match.evidence
    if (
        source.context_hash != context.source.context_hash
        or match.source_context_hash != source.context_hash
        or plan.source_selection_hash != source.selection.content_hash
        or plan.source_schema_hash != source.schema.content_hash
        or plan.destination_target_hash != match.read_identity.target_hash
        or plan.destination_read_principal_hash != match.read_identity.principal_hash
        or plan.destination_read_permission_hash != match.read_identity.permission_hash
        or plan.destination_read_context_hash != context.destination_context_hash
        or evidence.plan_hash != order.destination_match_plan_hash
        or evidence.destination_binding_hash != context.destination_binding_hash
        or evidence.relationship_scope_hash != source.relationship_scope.content_hash
        or evidence.source_origins_hash
        != protected_matching_origins_hash(source.source_origins)
        or set(source.source_origins) != set(index)
        or {item.dataset_id for item in evidence.models} != set(index)
        or (
            order.order is not None
            and order.order.destination_match_plan_hash != evidence.plan_hash
        )
    ):
        raise MigrationFoundationError("Company operation context evidence changed")


def _context_rows(
    context_hash: str,
    logical: Mapping[int, CompanyOperationLogicalRow],
    batches: tuple[OdooOriginBatch, ...],
    evidence: DestinationModelIdentityEvidence,
    expected: set[int],
    cancellation: CancellationProbe | None,
) -> dict[int, CompanyOperationContextRow]:
    results = {}
    ordinal = 1
    for batch in batches:
        require_not_cancelled(cancellation)
        if batch.first_row_ordinal != ordinal:
            raise MigrationFoundationError(
                "Company operation context origin order changed"
            )
        for offset, ident in enumerate(batch.odoo_ids):
            require_not_cancelled(cancellation)
            item = logical.get(ident)
            if (
                item is None
                or ident in results
                or ident not in expected
                or item.identity.origin.model.manifest.model != evidence.model
                or item.identity.origin.write_date != batch.write_dates[offset]
                or ordinal > len(evidence.rows)
            ):
                raise MigrationFoundationError(
                    "Company operation protected context row changed"
                )
            match = evidence.rows[ordinal - 1]
            decision = CompanyContextIdentityDecision.from_match(context_hash, match)
            if (
                match.source_row_number != ordinal
                or decision != item.identity.decision_for(context_hash)
            ):
                raise MigrationFoundationError(
                    "Company operation context identity changed"
                )
            results[ident] = CompanyOperationContextRow(item, decision, batch, offset)
            ordinal += 1
    if set(results) != expected or len(results) != len(evidence.rows):
        raise MigrationFoundationError("Company operation context row coverage changed")
    return results
