"""Compile existing group rows with the ordinary row-intent and schedule engine.

The output is a protected child DRAFT plan, not an ordinary ExecutionSnapshot.
Missing shared records remain exactly one logical creation obligation, and no
row or group obtains target authorization from this compilation.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

from impodo.application.data_version.company_group_child_compilation import (
    CompanyChildCompilationContext,
    CompanyChildCompilationDataset,
    CompanyGroupChildCompilationInputs,
)
from impodo.application.data_version.company_group_child_contracts import (
    CompanyGroupChildDraft,
    CompanyGroupChildTargetContext,
)
from impodo.application.data_version.company_group_child_masks import (
    CompanyChildRowAction,
)
from impodo.domain.execution_snapshot import (
    ExecutionDataset,
    ExecutionRow,
    RelationshipPlan,
    RestoredExecutionSchedule,
    restore_execution_schedule,
)
from impodo.domain.odoo.company_group_membership_review import CompanyMembershipKind
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationFoundationError, require_hash
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.models import BusinessReference
from impodo.domain.workspace.destination_matching import (
    DESTINATION_NO_WRITE_HANDLINGS,
    DestinationModelMatch,
)
from impodo.domain.workspace.portable_identity import (
    captured_scope_references,
    portable_components,
    portable_identity,
    scoped_identity,
)
from impodo.domain.workspace.transfer_execution_rows import (
    compile_transfer_row,
    plan_reviewed_transfer_rows,
    scalar_field_intent,
)


class ChildDraftUncompiledReason(StrEnum):
    """Protected row accounting, never an implied reuse or create."""

    LOGICAL_CREATE_REQUIRED = "LOGICAL_CREATE_REQUIRED"
    REVIEW_BLOCKED = "REVIEW_BLOCKED"
    DEPENDENCY_ORDER_BLOCKED = "DEPENDENCY_ORDER_BLOCKED"
    SCOPED_IDENTITY_NOT_QUALIFIED = "SCOPED_IDENTITY_NOT_QUALIFIED"
    ALIASED_IDENTITY_NOT_QUALIFIED = "ALIASED_IDENTITY_NOT_QUALIFIED"


@dataclass(frozen=True, slots=True, repr=False)
class ChildDraftUncompiledRow:
    dataset_id: str
    source_row: int
    logical_key: str
    reason: ChildDraftUncompiledReason


@dataclass(frozen=True, slots=True, repr=False)
class CompanyChildScopedMemberships:
    """Exact direct-assignment expectations; never writable relation intents."""

    dataset: str
    field_name: str | None
    kind: CompanyMembershipKind | None
    row_bindings: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.dataset, str) or not self.dataset
            or (self.field_name is None) != (self.kind is None)
            or (self.field_name is not None and (
                not isinstance(self.field_name, str)
                or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.field_name) is None
            ))
            or (self.kind is not None and not isinstance(self.kind, CompanyMembershipKind))
            or (self.row_bindings and self.kind is not CompanyMembershipKind.MANY2ONE)
            or len({row for row, _ in self.row_bindings}) != len(self.row_bindings)
            or tuple(sorted(self.row_bindings)) != self.row_bindings
        ):
            raise MigrationFoundationError("Scoped company membership expectations are invalid")
        for row_id, binding in self.row_bindings:
            if not isinstance(row_id, str) or not row_id:
                raise MigrationFoundationError("Scoped company membership row identity changed")
            require_hash(binding, "direct_company_binding_hash")


def company_child_membership_expectations(
    datasets: tuple[ExecutionDataset, ...],
    rows: tuple[ExecutionRow, ...],
    memberships: tuple[CompanyChildScopedMemberships, ...],
) -> dict[str, tuple[str, str]]:
    """Require complete read-only direct ownership on every scoped update that declares it."""
    scoped = tuple(dataset.dataset for dataset in datasets if dataset.scope_fields)
    if tuple(item.dataset for item in memberships) != scoped:
        raise MigrationFoundationError("Scoped company membership inventory changed")
    if not scoped:
        return {}
    by_dataset: dict[str, list[ExecutionRow]] = {dataset: [] for dataset in scoped}
    for row in rows:
        if row.dataset in by_dataset and row.disposition == "UPDATE":
            by_dataset[row.dataset].append(row)
    result = {}
    for item in memberships:
        updated = by_dataset[item.dataset]
        if item.field_name is None:
            if item.row_bindings:
                raise MigrationFoundationError("Undeclared scoped company membership expectation")
            continue
        if updated and item.kind is not CompanyMembershipKind.MANY2ONE:
            raise MigrationFoundationError("Scoped updates need a direct Many2one company assignment")
        if (
            {row for row, _ in item.row_bindings} != {row.row_id for row in updated}
            or any(field.field == item.field_name for row in updated for field in row.fields)
        ):
            raise MigrationFoundationError("Scoped company membership expectation coverage changed")
        for row_id, binding in item.row_bindings:
            result[row_id] = (item.field_name, binding)
    return result


def restore_company_scoped_memberships(
    raw_plan: Mapping[str, object], schedule: RestoredExecutionSchedule,
) -> tuple[CompanyChildScopedMemberships, ...]:
    """Reject a historical scoped v1 plan lacking direct ownership evidence."""
    version = raw_plan.get("contract_version")
    if type(version) is not int:
        raise MigrationFoundationError("Company child plan contract is invalid")
    if version == 1:
        if "scoped_memberships" in raw_plan:
            raise MigrationFoundationError("Unexpected scoped company membership evidence")
        memberships = ()
    elif version == 2:
        values = raw_plan.get("scoped_memberships")
        if not isinstance(values, list) or not values:
            raise MigrationFoundationError("Scoped company membership evidence is unavailable")
        try:
            memberships = tuple(
                CompanyChildScopedMemberships(
                    item["dataset"], item["field_name"],
                    CompanyMembershipKind(item["kind"]) if item["kind"] is not None else None,
                    tuple((pair[0], pair[1]) for pair in item["row_bindings"]),
                ) for item in values
            )
            if canonical_json([asdict(item) for item in memberships]) != canonical_json(values):
                raise ValueError("membership shape")
        except (KeyError, TypeError, ValueError, IndexError) as error:
            raise MigrationFoundationError("Protected scoped company membership evidence changed") from error
    else:
        raise MigrationFoundationError("Company child plan contract is unsupported")
    company_child_membership_expectations(schedule.datasets, schedule.rows, memberships)
    return memberships


@dataclass(frozen=True, slots=True, repr=False)
class CompanyChildDraftTransferPlan:
    """One group-owned child plan with all observed rows exactly accounted for."""

    child: CompanyGroupChildDraft
    child_receipt_hash: str
    review_hash: str
    ownership_hash: str
    mask_hash: str
    target_setup_hash: str
    datasets: tuple[ExecutionDataset, ...]
    rows: tuple[ExecutionRow, ...]
    relationship_plan: RelationshipPlan
    uncompiled: tuple[ChildDraftUncompiledRow, ...]
    scoped_memberships: tuple[CompanyChildScopedMemberships, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Only protected DRAFT storage can carry these rows and source values."""
        payload = {
            "contract_version": 2 if self.scoped_memberships else 1,
            "state": "DRAFT",
            "child": asdict(self.child),
            "child_receipt_hash": self.child_receipt_hash,
            "review_hash": self.review_hash,
            "ownership_hash": self.ownership_hash,
            "mask_hash": self.mask_hash,
            "target_setup_hash": self.target_setup_hash,
            "datasets": [asdict(item) for item in self.datasets],
            "rows": [item.portable_dict() for item in self.rows],
            "relationship_plan": self.relationship_plan.portable_dict(),
            "uncompiled": [asdict(item) for item in self.uncompiled],
        }
        if self.scoped_memberships:
            payload["scoped_memberships"] = [asdict(item) for item in self.scoped_memberships]
        return payload

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict())


_TEXT_SCOPE_KEY_TYPES = frozenset({"char", "text", "selection"})


def qualified_existing_parent_scope(
    match: DestinationModelMatch,
    matches: Mapping[str, DestinationModelMatch],
) -> bool:
    """One existing Many2one scope may reuse a unique unscoped parent only."""
    if not match.scope_fields:
        return True
    if (
        len(match.scope_fields) != 1
        or match.hierarchical_identity
        or len(match.scope_dataset_ids) != 1
        or match.scope_dataset_ids[0] == match.dataset_id
    ):
        return False
    parent = matches.get(match.scope_dataset_ids[0])
    return bool(
        parent is not None
        and not parent.scope_fields
        and parent.destination_handling in DESTINATION_NO_WRITE_HANDLINGS
        and all(
            item.ready
            and not item.destination_create_key_count
            and not item.omitted_source_row_numbers
            and item.destination_existing_key_count == item.source_distinct_key_count
            for item in (match, parent)
        )
    )


def qualified_existing_parent_key_types(
    match: DestinationModelMatch,
    matches: Mapping[str, DestinationModelMatch],
    source_fields: Mapping[str, Mapping[str, str]],
) -> bool:
    """Keep native integer and other scoped keys outside this qualified subset."""
    if not match.scope_fields:
        return True
    if not qualified_existing_parent_scope(match, matches):
        return False
    parent = matches[match.scope_dataset_ids[0]]
    return all(
        source_fields.get(item.model, {}).get(name) in _TEXT_SCOPE_KEY_TYPES
        for item in (match, parent)
        for name in item.key_fields
    )


def _scope_references(
    context: CompanyChildCompilationContext,
    source_fields: Mapping[str, Mapping[str, str]],
    cancellation: CancellationProbe | None,
) -> dict[str, tuple[tuple[BusinessReference, ...], ...]]:
    """Translate exact retained parent origins once into shared portable references."""
    datasets = {item.dataset.dataset_id: item for item in context.datasets}
    matches = {identifier: item.match for identifier, item in datasets.items()}
    parent_keys: dict[str, tuple[tuple[object, ...], ...]] = {}
    result = {}
    for item in context.datasets:
        require_not_cancelled(cancellation)
        match = item.match
        if not match.scope_fields or not qualified_existing_parent_key_types(match, matches, source_fields):
            continue
        parent_id = match.scope_dataset_ids[0]
        parent = datasets[parent_id]
        if parent_id not in parent_keys:
            keys = []
            for row in parent.iter_rows(cancellation=cancellation):
                if row.mask.action is not CompanyChildRowAction.REUSE_EXISTING:
                    raise MigrationFoundationError("Company matching-scope parent is not existing-only")
                values = row.as_source_row().values
                raw = tuple(values.get(name) for name in parent.match.key_fields)
                if any(type(value) is not str for value in raw):
                    raise MigrationFoundationError("Company matching-scope parent key is not a text value")
                keys.append(raw)
            parent_keys[parent_id] = tuple(keys)
        result[match.dataset_id] = captured_scope_references(
            parent_model=parent.match.model,
            parent_fields=parent.match.key_fields,
            parent_values=parent_keys[parent_id],
            parent_origins=parent.origins,
            owner_origins=item.origins,
            scope_field=match.scope_fields[0],
            owner_row_count=item.dataset.row_count,
        )
    return result


def company_child_parent_bindings(
    datasets: tuple[ExecutionDataset, ...], rows: tuple[ExecutionRow, ...],
) -> dict[BusinessReference, ExecutionRow]:
    """Require each retained direct scope to resolve one unchanged parent binding.

    A parent is existing-only and unscoped; no reference value or native ID
    is manufactured from a label. This qualification never permits a link
    mutation. The native crosswalk rechecks each returned exact parent row.
    """
    metadata = {dataset.dataset: dataset for dataset in datasets}
    parent_models = {
        dataset.target_model: dataset for dataset in datasets
        if not dataset.scope_fields and dataset.existing_policy == "reference"
    }
    needed_models = {
        scope.model for row in rows for scope in row.business_scope
        if isinstance(scope, BusinessReference)
    }
    parents: dict[BusinessReference, ExecutionRow] = {}
    for row in rows:
        if row.target_model not in needed_models or row.target_model not in parent_models:
            continue
        dataset = parent_models[row.target_model]
        if row.dataset != dataset.dataset:
            continue
        if (
            row.disposition != "UNCHANGED"
            or row.business_scope
            or row.fields
            or row.target_match_count != 1
            or not row.target_binding_hash
            or any(type(value) is not str or not value for value in row.business_identity)
        ):
            raise MigrationFoundationError("Company matching-scope parent binding is unqualified")
        reference = BusinessReference(
            row.target_model, row.business_identity, target_fields=dataset.identity_fields
        )
        if reference in parents:
            raise MigrationFoundationError("Company matching-scope parent is ambiguous")
        parents[reference] = row
    selected: dict[BusinessReference, ExecutionRow] = {}
    for row in rows:
        dataset = metadata[row.dataset]
        if not dataset.scope_fields and not row.business_scope:
            continue
        if (
            len(dataset.scope_fields) != 1
            or len(row.business_scope) != 1
            or not isinstance(reference := row.business_scope[0], BusinessReference)
            or reference not in parents
            or reference.scope
            or reference.target_scope_fields
            or reference.model == row.target_model
            or any(field.field in {*dataset.identity_fields, *dataset.scope_fields} for field in row.fields)
            or any(type(value) is not str or not value for value in row.business_identity)
            or row.source_identity != (scoped_identity(row.business_identity, (reference,)),)
        ):
            raise MigrationFoundationError("Company matching-scope parent identity is unqualified")
        selected[reference] = parents[reference]
    return selected


def restore_company_compiled_schedule(
    raw_plan: Mapping[str, object],
) -> RestoredExecutionSchedule:
    """Decode the same authenticated child schedule for preflight and native admission."""
    def mapping(value: object) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise TypeError("mapping")
        return value

    def dataset(value: object) -> ExecutionDataset:
        raw = mapping(value)
        result = ExecutionDataset(
            dataset=raw["dataset"],
            target_model=raw["target_model"],
            sequence=raw["sequence"],
            dependencies=tuple(raw["dependencies"]),
            existing_policy=raw["existing_policy"],
            identity_fields=tuple(raw["identity_fields"]),
            scope_fields=tuple(raw["scope_fields"]),
            field_types=tuple(tuple(item) for item in raw["field_types"]),
            field_digits=tuple((item[0], tuple(item[1])) for item in raw["field_digits"]),
        )
        if canonical_json(asdict(result)) != canonical_json(raw):
            raise ValueError("dataset")
        return result

    datasets, rows = raw_plan["datasets"], raw_plan["rows"]
    if not isinstance(datasets, list) or not isinstance(rows, list):
        raise TypeError("coverage")
    return restore_execution_schedule(
        tuple(dataset(item) for item in datasets),
        tuple(mapping(item) for item in rows),
        mapping(raw_plan["relationship_plan"]),
    )


def _uncompiled_reason(
    dataset: CompanyChildCompilationDataset,
    *,
    aliases: frozenset[str],
    order_ready: bool,
    scopes_qualified: bool,
    action: CompanyChildRowAction,
) -> ChildDraftUncompiledReason | None:
    if action is CompanyChildRowAction.GROUP_CREATE_DEPENDENT:
        return ChildDraftUncompiledReason.LOGICAL_CREATE_REQUIRED
    if action is CompanyChildRowAction.BLOCKED:
        return ChildDraftUncompiledReason.REVIEW_BLOCKED
    if not order_ready:
        return ChildDraftUncompiledReason.DEPENDENCY_ORDER_BLOCKED
    if dataset.match.scope_fields and not scopes_qualified:
        return ChildDraftUncompiledReason.SCOPED_IDENTITY_NOT_QUALIFIED
    if dataset.dataset.dataset_id in aliases:
        return ChildDraftUncompiledReason.ALIASED_IDENTITY_NOT_QUALIFIED
    return None


def _compile_dataset(
    context: CompanyChildCompilationContext,
    dataset: CompanyChildCompilationDataset,
    aliases: frozenset[str],
    *,
    order_ready: bool,
    scopes: tuple[tuple[BusinessReference, ...], ...] | None,
    cancellation: CancellationProbe | None,
) -> tuple[tuple[ExecutionRow, ...], tuple[ChildDraftUncompiledRow, ...], tuple[tuple[str, str], ...]]:
    match = dataset.match
    columns = {item.stable_key: item.source_name for item in dataset.dataset.columns}
    if tuple(columns.get(key) for key in match.source_column_keys) != match.key_fields:
        raise MigrationFoundationError("Company child matching fields changed")
    rows = []
    unresolved = []
    membership_bindings = []
    tokens: set[str] = set()
    for source in dataset.iter_rows(cancellation=cancellation):
        mask = source.mask
        reason = _uncompiled_reason(
            dataset, aliases=aliases, order_ready=order_ready,
            scopes_qualified=scopes is not None, action=mask.action
        )
        if reason is not None:
            unresolved.append(
                ChildDraftUncompiledRow(
                    dataset.dataset.dataset_id,
                    mask.source_row,
                    mask.logical_key,
                    reason,
                )
            )
            continue
        values = source.as_source_row().values
        raw = tuple(values.get(field) for field in match.key_fields)
        scope = scopes[mask.source_row - 1] if scopes is not None else ()
        if scope and any(type(value) is not str for value in raw):
            raise MigrationFoundationError("Company matching-scope key is not a text value")
        token = scoped_identity(raw, scope) if scope else portable_identity(raw)
        if (
            not token
            or token != source.identity.source_token
            or token in tokens
            or mask.destination_record_id is None
        ):
            raise MigrationFoundationError(
                "Company child portable matching identity changed"
            )
        tokens.add(token)
        components = portable_components(raw)
        row = compile_transfer_row(
            workspace_id=context.child.workspace_id,
            dataset_id=dataset.dataset.dataset_id,
            dataset_name=match.dataset_name,
            source_row=mask.source_row,
            model=match.model,
            identity_token=token,
            source_identity=(token,) if scope else components,
            business_identity=components,
            business_scope=scope,
            disposition="UPDATE"
            if mask.action is CompanyChildRowAction.UPDATE_EXISTING
            else "UNCHANGED",
            target_id=mask.destination_record_id,
            intents=tuple(
                scalar_field_intent(field, value)
                for field, value in source.scalar_values
            ),
        )
        rows.append(row)
        membership = dataset.scoped_membership
        if scope and row.disposition == "UPDATE" and membership is not None and membership.field_name is not None:
            expected = membership.bindings.get(mask.destination_record_id)
            if expected is None:
                raise MigrationFoundationError("Scoped company direct assignment expectation is missing")
            membership_bindings.append((row.row_id, expected))
    if len(rows) + len(unresolved) != dataset.dataset.row_count:
        raise MigrationFoundationError("Company child source row accounting changed")
    return tuple(rows), tuple(unresolved), tuple(sorted(membership_bindings))


def _compose_child_plan(
    inputs: CompanyGroupChildCompilationInputs,
    context: CompanyChildCompilationContext,
    target: CompanyGroupChildTargetContext,
    cancellation: CancellationProbe | None,
) -> CompanyChildDraftTransferPlan:
    match_hash = context.match_plan.content_hash
    if (
        context.child != target.child
        or target.company.target_hash != context.match_plan.destination_target_hash
        or target.company.context_hash
        != context.match_plan.destination_read_context_hash
        or context.child.projection.match_plan_hash != match_hash
        or context.order.destination_match_plan_hash != match_hash
    ):
        raise MigrationFoundationError("Company child compilation authority changed")
    aliases = frozenset(
        item.dataset_id for item in context.match_plan.identity_alias_bindings
    )
    order = context.order.order
    ready = context.order.ready and order is not None
    wave_by_id = (
        {item.dataset_id: item.wave for item in order.datasets}
        if ready and order is not None
        else {}
    )
    source_fields = {
        model.name: {field.name: field.type for field in model.fields}
        for model in context.schema.models
    }
    if ready and set(wave_by_id) != {
        dataset.dataset.dataset_id for dataset in context.datasets
    }:
        raise MigrationFoundationError("Company child dependency order changed")
    scopes_by_dataset = _scope_references(context, source_fields, cancellation)
    dataset_rows = []
    unresolved = []
    rows = []
    scoped_memberships = []
    ordered = sorted(
        context.datasets,
        key=lambda item: (
            wave_by_id.get(item.dataset.dataset_id) or 0,
            item.match.model,
        ),
    )
    for position, dataset in enumerate(ordered):
        require_not_cancelled(cancellation)
        compiled, blocked, membership_bindings = _compile_dataset(
            context, dataset, aliases, order_ready=ready,
            scopes=scopes_by_dataset.get(dataset.dataset.dataset_id),
            cancellation=cancellation,
        )
        fields = {intent.field for row in compiled for intent in row.fields}
        metadata = source_fields.get(dataset.match.model, {})
        if not fields <= set(metadata):
            raise MigrationFoundationError(
                "Reviewed company child field metadata changed"
            )
        dataset_rows.append(
            ExecutionDataset(
                dataset=dataset.match.dataset_name,
                target_model=dataset.match.model,
                sequence=position,
                dependencies=(),
                existing_policy="update"
                if any(row.disposition == "UPDATE" for row in compiled)
                else "reference",
                identity_fields=dataset.match.key_fields,
                scope_fields=dataset.match.scope_fields,
                field_types=tuple((field, metadata[field]) for field in sorted(fields)),
            )
        )
        if dataset.match.scope_fields:
            membership = dataset.scoped_membership
            if membership is None:
                raise MigrationFoundationError("Scoped company membership metadata is missing")
            scoped_memberships.append(CompanyChildScopedMemberships(
                dataset.match.dataset_name, membership.field_name, membership.kind, membership_bindings,
            ))
        unresolved.extend(blocked)
        rows.extend(compiled)
    waves = tuple(
        (dataset.match.dataset_name, wave_by_id.get(dataset.dataset.dataset_id) or 1)
        for dataset in ordered
    )
    planned, relationship_plan = plan_reviewed_transfer_rows(
        tuple(rows), tuple(dataset_rows), waves
    )
    require_not_cancelled(cancellation)
    if scoped_memberships:
        company_child_membership_expectations(tuple(dataset_rows), planned, tuple(scoped_memberships))
    if not unresolved and scopes_by_dataset:
        company_child_parent_bindings(tuple(dataset_rows), planned)
    # Every unresolved logical create occupies its observed position only; it
    # cannot acquire an ordinary proposed external ID or increment create totals.
    return CompanyChildDraftTransferPlan(
        context.child,
        inputs.mask_candidate.child_receipt_hash,
        inputs.mask_candidate.group_review_hash,
        inputs.mask_candidate.operation_ownership_hash,
        inputs.mask_candidate.content_hash,
        content_hash(asdict(target.setup)),
        tuple(dataset_rows),
        planned,
        relationship_plan,
        tuple(unresolved),
        tuple(scoped_memberships),
    )


def compile_company_group_child_drafts(
    inputs: CompanyGroupChildCompilationInputs,
    *,
    cancellation: CancellationProbe | None = None,
) -> tuple[CompanyChildDraftTransferPlan, ...]:
    """Compile every real child through the common row planner, without I/O.

    Existing scalar rows use exact matching tokens and verified field masks.
    Other logical effects stay explicitly uncompiled until group receipts,
    a complete compiler and fresh preflight can prove their safe continuation.
    """
    require_not_cancelled(cancellation)
    if not inputs.target_contexts or len(inputs.target_contexts) != len(
        inputs.contexts
    ):
        raise MigrationFoundationError(
            "Bind actual group child target setup before compilation"
        )
    return tuple(
        _compose_child_plan(inputs, context, target, cancellation)
        for context, target in zip(inputs.contexts, inputs.target_contexts, strict=True)
    )


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupCompiledDrafts:
    """Prepared plans and exact current DRAFT inputs; not a published receipt."""

    inputs: CompanyGroupChildCompilationInputs
    plans: tuple[CompanyChildDraftTransferPlan, ...]

    def __post_init__(self) -> None:
        receipt_hash = self.inputs.receipt.content_hash
        if tuple(
            plan.child for plan in self.plans
        ) != self.inputs.receipt.children or any(
            plan.child_receipt_hash != receipt_hash
            for plan in self.plans
        ):
            raise MigrationFoundationError(
                "Compiled company group child ownership changed"
            )
