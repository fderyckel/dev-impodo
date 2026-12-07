"""Rejoin protected company match rows to the shared portable source identities.

The shared matcher remains the authority for destination classification. This
helper derives only source tokens from the prepared context's captured operands
and exact observed origins, using the same identity functions as the matcher.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInput,
)
from impodo.application.destination_matching_service import (
    destination_governed_key_choices,
    destination_match_scope_candidates,
    selected_governed_transfer_problem,
)
from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.workspace.contracts import SchemaModel, SourceDataset
from impodo.domain.workspace.destination_matching import (
    DESTINATION_NO_WRITE_HANDLINGS,
    DestinationMatchPlan,
    DestinationModelMatch,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.hierarchical_transfer_identity import (
    HierarchyIdentitySpec,
    HierarchyTransferIdentityError,
    captured_hierarchy_references,
    hierarchy_identity_schema_problem,
    hierarchy_identity_token,
)
from impodo.domain.workspace.portable_identity import (
    captured_scope_references,
    portable_identity,
    scoped_identity,
)


def derive_company_context_source_tokens(
    source: CompanyContextMatchingInput,
    plan: DestinationMatchPlan,
    *,
    cancellation: CancellationProbe | None = None,
) -> dict[str, tuple[str, ...]]:
    """Return exact shared source tokens in frozen context row order.

    Empty tokens mean blank or explicitly omitted according to the plan's
    source row mask; no target IDs or decisions are inferred here.
    """
    require_not_cancelled(cancellation)
    if (
        plan.source_selection_hash != source.selection.content_hash
        or plan.source_schema_hash != source.schema.content_hash
        or plan.workspace_id != source.source_values.matching_workspace_id
    ):
        raise WorkspaceError(
            "Company matching identity belongs to another source context"
        )
    matches = {match.dataset_id: match for match in plan.model_matches}
    datasets = {dataset.dataset_id: dataset for dataset in source.selection.datasets}
    schemas = {model.name: model for model in source.schema.models}
    if (
        set(matches) != set(datasets)
        or len(datasets) != len(source.selection.datasets)
        or set(source.source_origins) != set(datasets)
        or set(source.source_origin_fields) != set(datasets)
        or len(schemas) != len(source.schema.models)
    ):
        raise WorkspaceError("The company matching identity model set changed")
    if (
        problem := selected_governed_transfer_problem(source.selection, source.schema)
    ) is not None:
        raise WorkspaceError(problem)
    governed = destination_governed_key_choices(source.selection, source.schema)
    scope_candidates = destination_match_scope_candidates(
        source.selection, source.schema, source.relationship_scope
    )
    _require_reviewed_relationship_matches(source, plan, matches, schemas)
    key_rows: dict[str, tuple[tuple[object, ...], ...]] = {}
    hierarchy_specs: dict[str, HierarchyIdentitySpec] = {}
    for dataset_id, dataset in datasets.items():
        require_not_cancelled(cancellation)
        match = matches[dataset_id]
        schema = schemas.get(match.model)
        if schema is None or not isinstance(dataset.source, OdooSourceBinding):
            raise WorkspaceError("The company matching source model is unavailable")
        _require_match_dataset(source, match, dataset)
        _require_origin_coverage(
            source.source_origins[dataset_id],
            source.source_origin_fields[dataset_id],
            dataset,
            schema,
        )
        choice = governed.get(dataset_id)
        if choice is not None and (
            choice.source_column_keys != match.source_column_keys
            or (choice.hierarchical_identity != match.hierarchical_identity)
            or (match.hierarchical_identity and choice.hierarchy_spec is None)
            or (not match.hierarchical_identity and match.scope_fields)
        ):
            raise WorkspaceError("The required company matching identity changed")
        if match.scope_fields:
            spec = _require_matching_scope(
                source, match, matches, schema, scope_candidates.get(dataset_id, ())
            )
            if spec is not None:
                if choice is not None and choice.hierarchy_spec != spec:
                    raise WorkspaceError(
                        "The required company hierarchy identity changed"
                    )
                hierarchy_specs[dataset_id] = spec
        values = source.source_values
        rows = (
            values.source_condition_rows(
                plan.workspace_id, dataset_id, match.source_column_keys
            )
            if match.hierarchical_identity
            else values.source_key_tuples(
                plan.workspace_id, dataset_id, match.source_column_keys
            )
        )
        if len(rows) != dataset.row_count or any(
            len(row) != len(match.key_fields) for row in rows
        ):
            raise WorkspaceError("The company matching identity rows changed")
        key_rows[dataset_id] = rows
    tokens: dict[str, tuple[str, ...]] = {}
    for dataset_id, match in matches.items():
        require_not_cancelled(cancellation)
        tokens[dataset_id] = _match_tokens(
            match,
            key_rows,
            source.source_origins,
            matches,
            hierarchy_specs.get(dataset_id),
        )
        _require_matching_counts(match, tokens[dataset_id])
    return tokens


def _require_match_dataset(
    source: CompanyContextMatchingInput,
    match: DestinationModelMatch,
    dataset: SourceDataset,
) -> None:
    columns = {column.stable_key: column.source_name for column in dataset.columns}
    binding = dataset.source
    reference = match.model in source.relationship_review.reference_models
    if (
        not isinstance(binding, OdooSourceBinding)
        or binding.context_hash != source.context_hash
        or binding.model != match.model
        or match.frozen_source_row_count != dataset.row_count
        or tuple(columns.get(key) for key in match.source_column_keys)
        != match.key_fields
        or (match.destination_handling == "reference_only" and not reference)
        or (
            reference
            and match.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS
        )
    ):
        raise WorkspaceError("The company matching source dataset changed")


def _require_origin_coverage(
    batches: tuple[OdooOriginBatch, ...],
    retained_fields: tuple[str, ...],
    dataset: SourceDataset,
    schema: SchemaModel,
) -> None:
    fields = {field.name: field for field in schema.fields}
    if retained_fields != tuple(sorted(set(retained_fields))) or any(
        name not in fields or not fields[name].relation for name in retained_fields
    ):
        raise WorkspaceError(
            "The protected company matching relationship fields changed"
        )
    ordinal = 1
    previous_id = 0
    for batch in batches:
        if (
            batch.first_row_ordinal != ordinal
            or batch.odoo_ids[0] <= previous_id
            or tuple(column.field_name for column in batch.relationships)
            != retained_fields
        ):
            raise WorkspaceError("The protected company matching origins changed")
        for column in batch.relationships:
            field = fields.get(column.field_name)
            if (
                field is None
                or field.type != column.kind
                or field.relation != column.relation_model
            ):
                raise WorkspaceError(
                    "The protected company matching relationships changed"
                )
        previous_id = batch.odoo_ids[-1]
        ordinal += batch.row_count
    if ordinal - 1 != dataset.row_count:
        raise WorkspaceError("The protected company matching origin coverage changed")


def _require_reviewed_relationship_matches(
    source: CompanyContextMatchingInput,
    plan: DestinationMatchPlan,
    matches: Mapping[str, DestinationModelMatch],
    schemas: Mapping[str, SchemaModel],
) -> None:
    """Do not admit match evidence for an uncaptured or unreviewed relationship."""
    fields = {
        name: {field.name: field for field in schema.fields}
        for name, schema in schemas.items()
    }
    for relationship in plan.relationship_matches:
        owner = matches.get(relationship.dataset_id)
        related = matches.get(relationship.related_dataset_id)
        field = fields.get(relationship.model, {}).get(relationship.field_name)
        if (
            owner is None
            or related is None
            or field is None
            or owner.model != relationship.model
            or related.model != relationship.related_model
            or relationship.related_key_fields != related.key_fields
            or field.type != relationship.kind
            or field.relation != related.model
            or field.required != relationship.required
            or relationship.field_name
            not in source.source_origin_fields[owner.dataset_id]
            or not source.relationship_review.allows(
                owner.model, relationship.field_name
            )
            or not relationship.source_evidence_available
            or relationship.source_owner_count != owner.source_row_count
        ):
            raise WorkspaceError(
                "The company matching relationship evidence is unreviewed or changed"
            )


def _require_matching_scope(
    source: CompanyContextMatchingInput,
    match: DestinationModelMatch,
    matches: Mapping[str, DestinationModelMatch],
    schema: SchemaModel,
    candidates: tuple[tuple[str, str], ...],
) -> HierarchyIdentitySpec | None:
    scope_models = []
    fields = {field.name: field for field in schema.fields}
    retained = set(source.source_origin_fields[match.dataset_id])
    for name, parent_id in zip(
        match.scope_fields, match.scope_dataset_ids, strict=True
    ):
        field = fields.get(name)
        parent = matches.get(parent_id)
        if (
            field is None
            or field.type != "many2one"
            or parent is None
            or field.relation != parent.model
            or name not in retained
            or not source.relationship_review.allows(match.model, name)
        ):
            raise WorkspaceError(
                "The required company matching relationship is unreviewed or changed"
            )
        scope_models.append(parent.model)
    if match.hierarchical_identity:
        try:
            spec = HierarchyIdentitySpec(
                match.model, match.key_fields, match.scope_fields, tuple(scope_models)
            )
        except HierarchyTransferIdentityError as error:
            raise WorkspaceError(str(error)) from error
        if (
            problem := hierarchy_identity_schema_problem(spec, schema.fields)
        ) is not None:
            raise WorkspaceError(problem)
        if match.omitted_source_row_numbers:
            raise WorkspaceError(
                "Keep every captured record and parent in the company hierarchy"
            )
        return spec
    if (
        len(match.scope_fields) != 1
        or match.scope_fields[0] not in {name for name, _ in candidates}
        or match.scope_dataset_ids[0] == match.dataset_id
        or matches[match.scope_dataset_ids[0]].scope_fields
    ):
        raise WorkspaceError("The required company matching scope is unqualified")
    return None


def _match_tokens(
    match: DestinationModelMatch,
    key_rows: Mapping[str, Sequence[Sequence[object]]],
    origins: Mapping[str, tuple[OdooOriginBatch, ...]],
    matches: Mapping[str, DestinationModelMatch],
    spec: HierarchyIdentitySpec | None,
) -> tuple[str, ...]:
    rows = key_rows[match.dataset_id]
    if spec is not None:
        try:
            references = captured_hierarchy_references(
                spec, key_rows=rows, origins=origins[match.dataset_id]
            )
            return tuple(
                hierarchy_identity_token(spec, reference) for reference in references
            )
        except HierarchyTransferIdentityError as error:
            raise WorkspaceError(str(error)) from error
    omitted = set(match.omitted_source_row_numbers)
    if match.scope_fields:
        parent = matches[match.scope_dataset_ids[0]]
        scopes = captured_scope_references(
            parent_model=parent.model,
            parent_fields=parent.key_fields,
            parent_values=key_rows[parent.dataset_id],
            parent_origins=origins[parent.dataset_id],
            owner_origins=origins[match.dataset_id],
            scope_field=match.scope_fields[0],
            owner_row_count=len(rows),
            excluded_parent_rows=parent.omitted_source_row_numbers,
            excluded_owner_rows=match.omitted_source_row_numbers,
        )
        return tuple(
            "" if number in omitted else scoped_identity(row, scope)
            for number, (row, scope) in enumerate(zip(rows, scopes, strict=True), 1)
        )
    return tuple(
        "" if number in omitted else portable_identity(row)
        for number, row in enumerate(rows, 1)
    )


def _require_matching_counts(
    match: DestinationModelMatch, tokens: tuple[str, ...]
) -> None:
    """Use the same exact inclusion counts as the shared aggregate match plan."""
    counts = Counter(token for token in tokens if token)
    if (
        len(tokens) != match.frozen_source_row_count
        or len(counts) != match.source_distinct_key_count
        or match.source_row_count - sum(counts.values()) != match.source_blank_row_count
        or sum(count > 1 for count in counts.values())
        != match.source_duplicate_key_count
    ):
        raise WorkspaceError(
            "The company matching identity counts do not match the captured source"
        )
