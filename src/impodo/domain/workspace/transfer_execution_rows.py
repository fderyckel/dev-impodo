"""Build exact reviewed row intents and schedule through the shared transfer engine."""

from __future__ import annotations

import re
from collections.abc import Sequence
from hashlib import sha256

from impodo.domain.execution_snapshot import (
    ExecutionDataset,
    ExecutionRow,
    FieldIntent,
    RelationshipPlan,
    plan_execution_rows,
    resequence_execution_rows,
)
from impodo.domain.shared.models import (
    canonical_json_bytes,
    portable_value,
    target_record_binding_hash,
)
from impodo.domain.workspace.errors import WorkspaceError

_MODEL_TOKEN = re.compile(r"[^a-z0-9_]+")


def scalar_field_intent(field: str, value: object) -> FieldIntent:
    return FieldIntent(
        field=field,
        action="SET_NULL" if value is None else "SET_VALUE",
        value=None if value is None else value,
    )


def compile_transfer_row(
    *,
    workspace_id: str,
    dataset_id: str,
    dataset_name: str,
    source_row: int,
    model: str,
    identity_token: str,
    source_identity: tuple[object, ...],
    business_identity: tuple[object, ...],
    business_scope: tuple[object, ...],
    disposition: str,
    target_id: int | None,
    intents: Sequence[FieldIntent],
) -> ExecutionRow:
    """Compile one already reviewed and matched row; not a write authority."""
    row_id = _row_id(workspace_id, dataset_id, source_row, model)
    return ExecutionRow(
        row_id=row_id,
        dataset=dataset_name,
        source_row=source_row,
        source_trace_id=row_id,
        source_identity=source_identity,
        target_model=model,
        business_identity=business_identity,
        business_scope=business_scope,
        disposition=disposition,
        target_match_count=1 if target_id is not None else 0,
        target_binding_hash=target_record_binding_hash(model, target_id)
        if target_id is not None
        else "",
        proposed_external_id=_external_id(workspace_id, model, identity_token)
        if target_id is None
        else "",
        fields=tuple(sorted(intents, key=lambda item: item.field)),
    )


def plan_reviewed_transfer_rows(
    rows: tuple[ExecutionRow, ...],
    datasets: tuple[ExecutionDataset, ...],
    dataset_waves: tuple[tuple[str, int], ...],
) -> tuple[tuple[ExecutionRow, ...], RelationshipPlan]:
    """Use one scheduler and refine reviewed dataset waves into row barriers."""
    planned_rows, relationship_plan = plan_execution_rows(rows, datasets)
    if relationship_plan.blockers:
        raise WorkspaceError(
            "The approved relationship order could not be compiled safely"
        )
    rank = {row.row_id: row.schedule_ordinal for row in planned_rows}
    rows_by_dataset: dict[str, list[str]] = {}
    for row in planned_rows:
        if row.disposition in {"CREATE", "UPDATE"}:
            rows_by_dataset.setdefault(row.dataset, []).append(row.row_id)
    components = []
    for wave in sorted({wave for _, wave in dataset_waves}):
        wave_rows = [
            row_id
            for dataset, reviewed_wave in dataset_waves
            if reviewed_wave == wave
            for row_id in rows_by_dataset.get(dataset, ())
        ]
        if wave_rows:
            components.append(tuple(sorted(wave_rows, key=rank.__getitem__)))
    return resequence_execution_rows(
        planned_rows, relationship_plan, datasets, tuple(components)
    )


def _row_id(workspace_id: str, dataset_id: str, source_row: int, model: str) -> str:
    return (
        "sha256:"
        + sha256(
            canonical_json_bytes(
                {
                    "workspace_id": workspace_id,
                    "dataset_id": dataset_id,
                    "source_row": source_row,
                    "target_model": model,
                }
            )
        ).hexdigest()
    )


def _external_id(workspace_id: str, model: str, key: str) -> str:
    namespace = sha256(workspace_id.encode("utf-8")).hexdigest()[:12]
    identity = sha256(
        canonical_json_bytes(
            {
                "target_model": model,
                "business_identity": portable_value((key,)),
            }
        )
    ).hexdigest()[:24]
    model_token = _MODEL_TOKEN.sub("_", model.casefold())
    return f"impodo_{namespace}.{model_token}_{identity}"
