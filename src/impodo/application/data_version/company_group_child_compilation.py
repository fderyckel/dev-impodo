"""Adapt authenticated group child rows to the shared compiler's source shape.

Every row travels with its exact group ownership mask. These are protected
compilation inputs, not an ordinary workspace SourceSnapshot, an approved
review package, a native write disposition, or a preflight receipt.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInput,
    CompanyContextMatchingInputs,
    CompanyContextSourceSchema,
)
from impodo.application.data_version.company_group_child_contracts import (
    CompanyGroupChildDraft,
    CompanyGroupChildDraftReceipt,
    CompanyGroupChildTargetContext,
)
from impodo.application.data_version.company_group_child_masks import (
    CompanyChildRowAction,
    CompanyChildRowMask,
    CompanyGroupChildMaskCandidate,
    build_company_child_masks,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyContextMatchEvidence,
    CompanyGroupIdentityCandidate,
)
from impodo.application.data_version.company_group_operation_ownership import (
    CompanyGroupOperationOwnershipCandidate,
)
from impodo.application.data_version.company_group_order_review import (
    CompanyContextOrderCandidate,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewCandidate,
)
from impodo.domain.odoo.company_group_membership_review import CompanyMembershipKind
from impodo.domain.odoo.company_group_review_decisions import CompanyLogicalReviewStatus
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.odoo_relationship_scope import OdooRelationshipScope
from impodo.domain.odoo_source_capture import (
    CancellationProbe,
    CaptureScalar,
    require_not_cancelled,
)
from impodo.domain.preparation.source import SourceRow
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.shared.models import target_record_binding_hash
from impodo.domain.workspace.contracts import SourceDataset, SourceSelection
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationIdentityRowEvidence,
    DestinationIdentityStatus,
)
from impodo.domain.workspace.destination_matching import (
    DestinationMatchPlan,
    DestinationModelMatch,
)
from impodo.domain.workspace.errors import WorkspaceError


@dataclass(frozen=True, slots=True, repr=False)
class CompanyScopedMembershipEvidence:
    """Only a retained direct Many2one assignment may witness an owned scoped update."""

    field_name: str | None
    kind: CompanyMembershipKind | None
    bindings: Mapping[int, str]


def scoped_direct_membership_evidence(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    ownership: CompanyGroupOperationOwnershipCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    *,
    cancellation: CancellationProbe | None = None,
) -> dict[tuple[str, str], CompanyScopedMembershipEvidence]:
    """Qualify exact observed ownership before any child reservation.

    Non-direct and incomplete membership never become a new write or global
    membership proof. Keep existing unscoped scalar behaviour unchanged.
    """
    scoped = {
        (match.source_context_hash, item.dataset_id)
        for match in matches for item in match.plan.model_matches if item.scope_fields
    }
    if not scoped:
        return {}
    manifests = {model.manifest.dataset_id: model.manifest for model in inputs.projection.models}
    updates: dict[tuple[str, str], set[int]] = {}
    for dataset_id, owners in ownership.models:
        for owner in owners:
            require_not_cancelled(cancellation)
            if owner.status is not CompanyLogicalReviewStatus.UPDATE_CANDIDATE:
                continue
            target_id = owner.destination_record_id
            for context_hash in owner.source_context_hashes:
                key = (context_hash, dataset_id)
                if key not in scoped:
                    continue
                if target_id is None:
                    raise MigrationFoundationError("Scoped company update target is unavailable")
                updates.setdefault(key, set()).add(target_id)
    result = {}
    for match in matches:
        require_not_cancelled(cancellation)
        context_hash = match.source_context_hash
        mapped = mapping.context_for(context_hash)
        target_company_id = mapped.destination_company.company_id
        company_binding = target_record_binding_hash("res.company", target_company_id)
        records = {}
        for record in match.scalar_records or ():
            require_not_cancelled(cancellation)
            if record.target_id not in updates.get((context_hash, record.dataset_id), ()):
                continue
            key = (record.dataset_id, record.target_id)
            if key in records:
                raise MigrationFoundationError("Scoped company assignment observation is duplicated")
            records[key] = record
        for model in match.plan.model_matches:
            key = (context_hash, model.dataset_id)
            if key not in scoped:
                continue
            manifest = manifests[model.dataset_id]
            field_name = manifest.membership_field
            kind = None
            bindings = {}
            if field_name is not None:
                kinds = tuple(
                    CompanyMembershipKind(rule[1]) for rule in manifest.relationship_rules
                    if rule[0] == field_name and rule[2] == "res.company"
                )
                if len(kinds) != 1:
                    raise MigrationFoundationError("Scoped company membership metadata changed")
                kind = kinds[0]
                for target_id in updates.get(key, ()):
                    require_not_cancelled(cancellation)
                    record = records.get((model.dataset_id, target_id))
                    member = record.membership if record is not None else None
                    if (
                        kind is not CompanyMembershipKind.MANY2ONE
                        or record is None
                        or record.model != model.model
                        or record.source_context_hash != context_hash
                        or record.destination_context_hash != mapped.destination_context_hash
                        or record.mapping_hash != mapping.content_hash
                        or member is None
                        or member.kind is not kind
                        or member.field_name != field_name
                        or member.company_ids != (target_company_id,)
                    ):
                        raise MigrationFoundationError(
                            "Scoped updates require the exact observed direct company assignment"
                        )
                    bindings[target_id] = company_binding
            result[key] = CompanyScopedMembershipEvidence(field_name, kind, MappingProxyType(bindings))
    if set(result) != scoped:
        raise MigrationFoundationError("Scoped company membership coverage changed")
    return result


@dataclass(frozen=True, slots=True, repr=False)
class CompanyChildCompilationRow:
    """One source row together with its protected candidate field restriction."""

    mask: CompanyChildRowMask
    _source_values: tuple[tuple[str, CaptureScalar], ...]
    scalar_values: tuple[tuple[str, CaptureScalar], ...]
    identity: DestinationIdentityRowEvidence

    def as_source_row(self) -> SourceRow:
        """Give the common compiler a fresh row, never a mutable retained cell."""
        return SourceRow(self.mask.source_row, dict(self._source_values))


@dataclass(frozen=True, slots=True, repr=False)
class CompanyChildCompilationDataset:
    """Exact per-context row population and matched relationship provenance."""

    dataset: SourceDataset
    match: DestinationModelMatch
    origins: tuple[OdooOriginBatch, ...]
    _source: CompanyContextMatchingInput
    _masks: tuple[CompanyChildRowMask, ...]
    _identities: tuple[DestinationIdentityRowEvidence, ...]
    _reviewed_values: tuple[tuple[tuple[str, CaptureScalar], ...], ...]
    scoped_membership: CompanyScopedMembershipEvidence | None = None

    def __post_init__(self) -> None:
        if (
            len(self._masks) != self.dataset.row_count
            or len(self._reviewed_values) != self.dataset.row_count
            or len(self._identities) != self.dataset.row_count
            or self.dataset.dataset_id != self.match.dataset_id
        ):
            raise MigrationFoundationError(
                "Company child compiler row coverage changed"
            )

    def iter_rows(
        self, *, cancellation: CancellationProbe | None = None
    ) -> Iterator[CompanyChildCompilationRow]:
        """Pair each immutable mask with the exact authenticated typed source row."""
        require_not_cancelled(cancellation)
        source_rows = self._source.iter_full_rows(self.dataset.dataset_id)
        for source, mask, reviewed, identity in zip(
            source_rows,
            self._masks,
            self._reviewed_values,
            self._identities,
            strict=True,
        ):
            require_not_cancelled(cancellation)
            if (
                source.number != mask.source_row
                or identity.source_row_number != source.number
                or (
                    mask.action
                    in (
                        CompanyChildRowAction.UPDATE_EXISTING,
                        CompanyChildRowAction.REUSE_EXISTING,
                    )
                    and (
                        identity.status is not DestinationIdentityStatus.TARGET_UNIQUE
                        or identity.target_id != mask.destination_record_id
                    )
                )
                or (
                    mask.action is CompanyChildRowAction.GROUP_CREATE_DEPENDENT
                    and identity.status is not DestinationIdentityStatus.TARGET_MISSING
                )
                or mask.scalar_fields != tuple(field for field, _ in reviewed)
                or any(
                    field not in source.values
                    or type(source.values[field]) is not type(value)
                    or source.values[field] != value
                    for field, value in reviewed
                )
            ):
                raise MigrationFoundationError(
                    "Company child compiler source or field values changed"
                )
            yield CompanyChildCompilationRow(
                mask, tuple(source.values.items()), reviewed, identity
            )
        require_not_cancelled(cancellation)


@dataclass(frozen=True, slots=True, repr=False)
class CompanyChildCompilationContext:
    """Inputs retain the admitted singleton, not an invented child workbench."""

    child: CompanyGroupChildDraft
    selection: SourceSelection
    schema: CompanyContextSourceSchema
    relationship_scope: OdooRelationshipScope
    match_plan: DestinationMatchPlan
    order: CompanyContextOrderCandidate
    datasets: tuple[CompanyChildCompilationDataset, ...]


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupChildCompilationInputs:
    """Protected source/matching inputs still requiring shared review and preflight."""

    mask_candidate: CompanyGroupChildMaskCandidate
    receipt: CompanyGroupChildDraftReceipt
    contexts: tuple[CompanyChildCompilationContext, ...]
    target_contexts: tuple[CompanyGroupChildTargetContext, ...] = ()

    def __post_init__(self) -> None:
        if (
            self.receipt.content_hash != self.mask_candidate.child_receipt_hash
            or tuple(item.child for item in self.contexts) != self.receipt.children
        ):
            raise MigrationFoundationError("Company child compilation receipt changed")
        if self.target_contexts and tuple(
            item.child for item in self.target_contexts
        ) != tuple(item.child for item in self.contexts):
            raise MigrationFoundationError(
                "Company child compilation target coverage changed"
            )


def _update_values(
    ownership: CompanyGroupOperationOwnershipCandidate,
    cancellation: CancellationProbe | None,
) -> dict[tuple[str, str], tuple[tuple[str, CaptureScalar], ...]]:
    """Index approved-to-review scalar candidates once, across all child views."""
    values: dict[tuple[str, str], list[tuple[str, CaptureScalar]]] = {}
    for _, owners in ownership.models:
        for owner in owners:
            require_not_cancelled(cancellation)
            if owner.status is not CompanyLogicalReviewStatus.UPDATE_CANDIDATE:
                continue
            for decision in owner.effects:
                effect = decision.comparison.effect
                for context in effect.source_context_hashes:
                    values.setdefault((owner.owner_key, context), []).append(
                        (effect.field_name, effect.proposed_value)
                    )
    return {
        key: tuple(sorted(fields, key=lambda item: item[0]))
        for key, fields in values.items()
    }


def build_company_child_compilation_inputs(
    full_source: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    ownership: CompanyGroupOperationOwnershipCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    draft: CompanyGroupDraftRevision,
    children: CompanyGroupChildDraftReceipt,
    *,
    cancellation: CancellationProbe | None = None,
) -> CompanyGroupChildCompilationInputs:
    """Prepare the exact common source-row contract and row-level restrictions.

    The caller must first reauthenticate the accepted full source and reopen
    the actual persisted current child receipt. No database or RPC is used
    here. Later shared compilation must consume the source row and mask
    together, resolve logical create receipts, and obtain real review/preflight
    authority; these inputs alone cannot compile or publish an execution.
    """
    candidate = build_company_child_masks(
        full_source,
        mapping,
        identity,
        review,
        ownership,
        matches,
        draft,
        children,
        cancellation=cancellation,
    )
    values = _update_values(ownership, cancellation)
    memberships = scoped_direct_membership_evidence(
        full_source, mapping, ownership, matches, cancellation=cancellation
    )
    contexts = []
    for masks, source, match, order in zip(
        candidate.contexts,
        full_source.contexts,
        matches,
        review.order.contexts,
        strict=True,
    ):
        require_not_cancelled(cancellation)
        selections = {item.dataset_id: item for item in source.selection.datasets}
        model_matches = {item.dataset_id: item for item in match.plan.model_matches}
        identities = {item.dataset_id: item.rows for item in match.evidence.models}
        datasets = []
        for dataset_id, rows in masks.datasets:
            require_not_cancelled(cancellation)
            dataset = selections[dataset_id]
            if len(rows) != dataset.row_count:
                raise MigrationFoundationError(
                    "Company child compiler row coverage changed"
                )
            try:
                source.source_values.require_columns(
                    dataset_id, tuple(item.stable_key for item in dataset.columns)
                )
            except WorkspaceError as error:
                raise MigrationFoundationError(
                    "Company child compiler requires complete authenticated source columns"
                ) from error
            expected = []
            for row in rows:
                require_not_cancelled(cancellation)
                expected.append(
                    values[(row.logical_key, source.context_hash)]
                    if row.action is CompanyChildRowAction.UPDATE_EXISTING
                    else ()
                )
            datasets.append(
                CompanyChildCompilationDataset(
                    dataset,
                    model_matches[dataset_id],
                    source.source_origins[dataset_id],
                    source,
                    rows,
                    identities[dataset_id],
                    tuple(expected),
                    memberships.get((source.context_hash, dataset_id)),
                )
            )
        contexts.append(
            CompanyChildCompilationContext(
                masks.child,
                source.selection,
                source.schema,
                source.relationship_scope,
                match.plan,
                order,
                tuple(datasets),
            )
        )
    require_not_cancelled(cancellation)
    return CompanyGroupChildCompilationInputs(candidate, children, tuple(contexts))
