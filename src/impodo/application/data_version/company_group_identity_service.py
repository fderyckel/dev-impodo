"""Join protected shared-matcher evidence back to accepted logical origins.

These are protected identity and scalar comparison candidates, not a
destination admission or approval receipt. The caller must run the shared matcher with independently verified
singleton access. Scalar, directly scoped and hierarchical tokens come from
the shared identity functions over exact retained singleton origins.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from impodo.application.data_version.company_context_identity_tokens import (
    derive_company_context_source_tokens,
)
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInput,
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_group_direct_create import (
    CompanyDirectCreateModelReadEvidence,
)
from impodo.application.data_version.company_source_projection import (
    AcceptedArchiveCompanyProjection,
    CompanySourceProjectionService,
)
from impodo.domain.odoo.company_destination_impact_review import (
    CompanyDestinationImpactReviewer,
)
from impodo.domain.odoo.company_destination_values import CompanyDestinationScalarRecord
from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityDecision,
    CompanyGroupIdentityReconciler,
    CompanyLogicalIdentityDecision,
)
from impodo.domain.odoo.company_group_membership_review import (
    CompanySourceMembershipReview,
    review_company_source_membership,
)
from impodo.domain.odoo.company_group_source_review import (
    CompanySourceValueReview,
    review_company_source_values,
)
from impodo.domain.odoo.company_group_value_review import (
    CompanyLogicalValueReview,
    compare_company_logical_values,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_source_projection import (
    CompanyContextRecord,
    CompanyLogicalRecord,
    CompanyProjectionModel,
)
from impodo.domain.odoo.contracts import MetadataSnapshot
from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.shared.access import Actor
from impodo.domain.shared.models import OdooReadIdentity
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationIdentityRowEvidence,
    DestinationIdentityStatus,
    DestinationMatchIdentityEvidence,
    protected_matching_origins_hash,
)
from impodo.domain.workspace.destination_matching import DestinationMatchPlan
from impodo.domain.workspace.errors import WorkspaceError


@dataclass(frozen=True, slots=True, repr=False)
class CompanyContextMatchEvidence:
    """A completed shared matching result and corresponding business read probes."""

    source_context_hash: str
    plan: DestinationMatchPlan
    evidence: DestinationMatchIdentityEvidence
    read_identity: OdooReadIdentity
    final_read_identity: OdooReadIdentity
    scalar_records: tuple[CompanyDestinationScalarRecord, ...] | None = field(
        default=None, repr=False
    )
    semantic_snapshot_hashes: tuple[str, str] | None = None
    direct_create_models: tuple[CompanyDirectCreateModelReadEvidence, ...] = ()
    direct_create_metadata: MetadataSnapshot | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupIdentityCandidate:
    """Protected logical identities and value reviews, never execution authority."""

    projection_hash: str
    mapping_hash: str
    context_plan_hashes: tuple[tuple[str, str], ...]
    models: tuple[tuple[str, tuple[CompanyLogicalIdentityDecision, ...]], ...]
    review_models: tuple[tuple[str, tuple[CompanyLogicalValueReview, ...]], ...]


@dataclass(slots=True)
class _ContextModelRows:
    """One checked context with ordered match and protected origin cursors."""

    source: CompanyContextMatchingInput = field(repr=False)
    rows: tuple[DestinationIdentityRowEvidence, ...] = field(repr=False)
    origins: tuple[OdooOriginBatch, ...] = field(repr=False)
    destination_limit_reached: bool
    destination_scalars: dict[int, CompanyDestinationScalarRecord] = field(repr=False)
    next_row: int = 0
    batch_index: int = 0
    batch_offset: int = 0

    def match(self, context: CompanyContextRecord) -> CompanyContextIdentityDecision:
        if self.next_row >= len(self.rows):
            raise MigrationFoundationError(
                "Company context matching rows are incomplete"
            )
        row = self.rows[self.next_row]
        self.next_row += 1
        if row.source_row_number != self.next_row:
            raise MigrationFoundationError("Company context matching identity changed")
        # The matching token has already been rederived with the shared
        # identity functions. Fence its actual typed operands and protected
        # links against the post-matching authenticated source scan.
        try:
            self.source.source_values.require_observed_row(context, self.next_row)
        except WorkspaceError as error:
            raise MigrationFoundationError(
                "Company context matching operands changed"
            ) from error
        self._require_origin(context)
        if self.destination_limit_reached and row.status in (
            DestinationIdentityStatus.TARGET_UNIQUE,
            DestinationIdentityStatus.TARGET_MISSING,
        ):
            raise MigrationFoundationError(
                "Company destination matching read is incomplete"
            )
        return CompanyContextIdentityDecision.from_match(
            context.context.context_hash, row
        )

    def _require_origin(self, context: CompanyContextRecord) -> None:
        """Visit each protected page once, without a row or company lookup."""
        if self.batch_index >= len(self.origins):
            raise MigrationFoundationError("Company context origins are incomplete")
        batch = self.origins[self.batch_index]
        offset = self.batch_offset
        if (
            batch.first_row_ordinal + offset != self.next_row
            or batch.odoo_ids[offset] != context.origin.record_id
            or batch.write_dates[offset] != context.origin.write_date
        ):
            raise MigrationFoundationError("Company context origin changed")
        if batch.relationships:
            observed = dict(context.relationships)
            if any(
                observed.get(column.field_name) != column.values[offset]
                for column in batch.relationships
            ):
                raise MigrationFoundationError(
                    "Company context relationship origins changed"
                )
        self.batch_offset += 1
        if self.batch_offset == batch.row_count:
            self.batch_index += 1
            self.batch_offset = 0


class CompanyGroupIdentityService:
    """Reconcile exact shared identity evidence without recreating the matcher."""

    def __init__(self, projection: CompanySourceProjectionService) -> None:
        self._projection = projection

    def reconcile(
        self,
        source_workspace_id: str,
        *,
        actor: Actor,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        matches: Sequence[CompanyContextMatchEvidence],
        cancellation: CancellationProbe | None = None,
    ) -> CompanyGroupIdentityCandidate:
        """Join per-context evidence using one authenticated source scan.

        No additional source scan is needed. Match tokens are derived from
        the prepared source with the shared identity functions;
        actual retained scalar and relationship operands are rechecked.
        Returned decisions remain provisional for group review and require
        later destination generation/access/metadata, complete membership
        and root-impact checks, dependency planning and approvals.
        """
        require_not_cancelled(cancellation)
        accepted = inputs.projection
        if (
            inputs.source_workspace_id != source_workspace_id
            or accepted.receipt.acceptance.package_hash != mapping.source_package_hash
            or accepted.receipt.acceptance.request_hash
            != mapping.acceptance_request_hash
            or accepted.receipt.acceptance.scope_hash != mapping.source_scope_hash
        ):
            raise MigrationFoundationError(
                "Company identity matching needs the accepted source and mapping"
            )
        models = {model.manifest.dataset_id: model for model in accepted.models}
        rows, plan_hashes = _prepare_contexts(
            inputs, mapping, matches, models, cancellation
        )
        reconcilers: dict[str, CompanyGroupIdentityReconciler] = {}
        source_reviews: dict[
            str, list[tuple[CompanySourceValueReview, CompanySourceMembershipReview]]
        ] = {}

        def consume(logical: CompanyLogicalRecord) -> None:
            dataset_id = logical.model.manifest.dataset_id
            if dataset_id not in reconcilers:
                if dataset_id not in models or logical.model != models[dataset_id]:
                    raise MigrationFoundationError(
                        "Company identity source model changed"
                    )
                reconcilers[dataset_id] = CompanyGroupIdentityReconciler(logical.model)
            decisions = []
            for context in logical.visible_records():
                require_not_cancelled(cancellation)
                context_hash = context.context.context_hash
                checked = rows[(dataset_id, context_hash)]
                decisions.append(checked.match(context))
            reconcilers[dataset_id].add(logical, decisions)
            source_reviews.setdefault(dataset_id, []).append(
                (review_company_source_values(logical, mapping),
                 review_company_source_membership(logical, mapping))
            )

        actual = (
            self._projection.scan_archive(
                accepted.receipt.acceptance.project_id, accepted.receipt.acceptance.data_version_id,
                expected_acceptance_request_hash=accepted.receipt.acceptance.request_hash,
                actor=actor, consume_logical=consume, cancellation=cancellation,
            )
            if isinstance(accepted, AcceptedArchiveCompanyProjection)
            else self._projection.scan(
                source_workspace_id, actor=actor, consume_logical=consume, cancellation=cancellation,
            )
        )
        if actual != accepted:
            raise MigrationFoundationError(
                "Accepted company source changed during identity reconciliation"
            )
        if any(
            checked.next_row != len(checked.rows)
            or checked.batch_index != len(checked.origins)
            for checked in rows.values()
        ):
            raise MigrationFoundationError(
                "Company context matching row coverage changed"
            )
        results = []
        reviews = []
        impacts = CompanyDestinationImpactReviewer(mapping)
        for model in actual.models:
            require_not_cancelled(cancellation)
            dataset_id = model.manifest.dataset_id
            reconciler = reconcilers.get(dataset_id)
            if reconciler is None:
                reconciler = CompanyGroupIdentityReconciler(model)
            logical_decisions = reconciler.finish()
            results.append((dataset_id, logical_decisions))
            model_reviews = []
            for identity, (source, membership) in zip(
                logical_decisions, source_reviews.get(dataset_id, []), strict=True
            ):
                require_not_cancelled(cancellation)
                model_reviews.append(_logical_review(identity, source, membership, rows, impacts))
            reviews.append((dataset_id, tuple(model_reviews)))
        return CompanyGroupIdentityCandidate(
            actual.receipt.content_hash,
            mapping.content_hash,
            plan_hashes,
            tuple(results),
            tuple(reviews),
        )


def _logical_review(
    identity: CompanyLogicalIdentityDecision,
    source: CompanySourceValueReview,
    membership: CompanySourceMembershipReview,
    rows: dict[tuple[str, str], _ContextModelRows],
    impacts: CompanyDestinationImpactReviewer,
) -> CompanyLogicalValueReview:
    dataset_id = identity.origin.model.manifest.dataset_id
    records = {}
    for decision in identity.decisions:
        target = decision.destination_record_id
        if target is not None:
            record = rows[(dataset_id, decision.context_hash)].destination_scalars.get(target)
            if record is not None:
                records[decision.context_hash] = record
    return compare_company_logical_values(identity, source, membership, records, impacts)


def _require_matching_tokens(
    rows: tuple[DestinationIdentityRowEvidence, ...], tokens: tuple[str, ...]
) -> None:
    """Require exact shared source keys and their source-side classifications."""
    if len(rows) != len(tokens):
        raise MigrationFoundationError("Company context matching identity changed")
    counts = Counter(token for token in tokens if token)
    for row, token in zip(rows, tokens, strict=True):
        if row.source_token != token or (
            row.status is not DestinationIdentityStatus.OMITTED
            and (
                (not token) != (row.status is DestinationIdentityStatus.SOURCE_BLANK)
                or (bool(token) and counts[token] > 1)
                != (row.status is DestinationIdentityStatus.SOURCE_DUPLICATE)
            )
        ):
            raise MigrationFoundationError("Company context matching identity changed")


def _prepare_contexts(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    matches: Sequence[CompanyContextMatchEvidence],
    models: dict[str, CompanyProjectionModel],
    cancellation: CancellationProbe | None,
) -> tuple[dict[tuple[str, str], _ContextModelRows], tuple[tuple[str, str], ...]]:
    """Check scope, plan and complete row coverage once per context/model."""
    accepted = inputs.projection
    expected_models = set(models)
    if expected_models != {receipt.dataset_id for receipt in accepted.receipt.models}:
        raise MigrationFoundationError("Company identity source model set changed")
    summaries = {
        receipt.dataset_id: dict(receipt.context_row_counts)
        for receipt in accepted.receipt.models
    }
    for model in models.values():
        mapping.require_model(model)
    model_names = tuple(sorted(model.manifest.model for model in models.values()))
    by_context = {match.source_context_hash: match for match in matches}
    if len(by_context) != len(matches) or set(by_context) != {
        context.source.context_hash for context in mapping.contexts
    }:
        raise MigrationFoundationError(
            "Match every selected company context exactly once"
        )
    result: dict[tuple[str, str], _ContextModelRows] = {}
    identity_fields: dict[str, tuple[object, ...]] = {}
    plan_hashes = []
    for context in mapping.contexts:
        require_not_cancelled(cancellation)
        context_hash = context.source.context_hash
        checked = by_context[context_hash]
        source = inputs.context_for(context_hash)
        plan = checked.plan
        plan_hash = plan.content_hash
        context.require_read_identity(checked.read_identity, model_names)
        context.require_read_identity(
            checked.final_read_identity, model_names, previous=checked.read_identity
        )
        if (
            plan.source_selection_hash != source.selection.content_hash
            or plan.source_schema_hash != source.schema.content_hash
        ):
            raise MigrationFoundationError(
                "Company matching evidence does not match its accepted source context"
            )
        if (
            checked.evidence.relationship_scope_hash
            != source.relationship_scope.content_hash
            or checked.evidence.source_origins_hash
            != protected_matching_origins_hash(source.source_origins)
        ):
            raise MigrationFoundationError(
                "Company matching relationship or origin evidence changed"
            )
        if (
            checked.evidence.plan_hash != plan_hash
            or checked.evidence.destination_binding_hash
            != context.destination_binding_hash
            or plan.destination_target_hash != checked.read_identity.target_hash
            or plan.destination_read_principal_hash
            != checked.read_identity.principal_hash
            or plan.destination_read_permission_hash
            != checked.read_identity.permission_hash
            or plan.destination_read_context_hash != context.destination_context_hash
            or plan.workspace_id != mapping.destination_binding.workspace_id
        ):
            raise MigrationFoundationError(
                "Company matching evidence does not match its reviewed destination context"
            )
        scalar_records = _index_destination_scalars(checked, mapping, models)
        model_matches = {match.dataset_id: match for match in plan.model_matches}
        evidence = {item.dataset_id: item for item in checked.evidence.models}
        if set(model_matches) != expected_models or set(evidence) != expected_models:
            raise MigrationFoundationError(
                "Company matching evidence model set changed"
            )
        try:
            tokens = derive_company_context_source_tokens(
                source, plan, cancellation=cancellation
            )
        except WorkspaceError as error:
            raise MigrationFoundationError(
                "Company context matching identity evidence is unavailable or changed"
            ) from error
        for dataset_id, model in models.items():
            match = model_matches[dataset_id]
            model_evidence = evidence[dataset_id]
            columns = {
                column.stable_key: column.source_name for column in model.columns
            }
            identity = (
                match.key_fields,
                match.scope_fields,
                match.scope_dataset_ids,
                match.destination_handling,
                match.row_inclusion,
            )
            if (
                match.model != model.manifest.model
                or model_evidence.model != match.model
                or match.frozen_source_row_count
                != summaries[dataset_id].get(context_hash)
                or len(model_evidence.rows) != match.frozen_source_row_count
                or tuple(
                    row.source_row_number
                    for row in model_evidence.rows
                    if row.status is DestinationIdentityStatus.OMITTED
                )
                != match.omitted_source_row_numbers
                or tuple(columns.get(key) for key in match.source_column_keys)
                != match.key_fields
                or identity_fields.setdefault(dataset_id, identity) != identity
            ):
                raise MigrationFoundationError(
                    "Company matching evidence source rows or reviewed identity changed"
                )
            _require_matching_tokens(model_evidence.rows, tokens[dataset_id])
            result[(dataset_id, context_hash)] = _ContextModelRows(
                source,
                model_evidence.rows,
                source.source_origins[dataset_id],
                match.destination_limit_reached,
                scalar_records.get(dataset_id, {}),
            )
        plan_hashes.append((context_hash, plan_hash))
    return result, tuple(plan_hashes)


def _index_destination_scalars(
    checked: CompanyContextMatchEvidence,
    mapping: CompanyProjectionMapping,
    models: dict[str, CompanyProjectionModel],
) -> dict[str, dict[int, CompanyDestinationScalarRecord]]:
    """Fence comparison records to the exact checked unique matcher targets."""
    if checked.scalar_records is None:
        # An identity-only caller has no comparison evidence, not blank values.
        return {}
    context = mapping.context_for(checked.source_context_hash)
    result: dict[str, dict[int, CompanyDestinationScalarRecord]] = {}
    expected = {
        model.dataset_id: {row.target_id for row in model.rows if row.target_id is not None}
        for model in checked.evidence.models
    }
    fields = {
        dataset_id: {name for name, _, _ in model.manifest.scalar_rules}
        for dataset_id, model in models.items()
    }
    for record in checked.scalar_records:
        model = models.get(record.dataset_id)
        targets = result.setdefault(record.dataset_id, {})
        names = {name for name, _ in record.values}
        unavailable = set(record.unavailable_fields)
        if (
            model is None
            or record.model != model.manifest.model
            or record.mapping_hash != mapping.content_hash
            or record.source_context_hash != checked.source_context_hash
            or record.destination_context_hash != context.destination_context_hash
            or record.target_id not in expected.get(record.dataset_id, set())
            or record.target_id in targets
            or names & unavailable
            or names | unavailable != fields[record.dataset_id]
        ):
            raise MigrationFoundationError("Company destination comparison evidence changed")
        targets[record.target_id] = record
    if any(set(result.get(dataset_id, {})) != targets for dataset_id, targets in expected.items()):
        raise MigrationFoundationError("Company destination comparison evidence is incomplete")
    return result
