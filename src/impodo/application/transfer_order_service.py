"""Build deterministic transfer ordering without contacting Odoo."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from impodo.domain.execution.dependency_scheduler import (
    DependencyEdge,
    DependencyNode,
    schedule_dependencies,
)
from impodo.domain.odoo_relationship_scope import OdooRelationshipScope
from impodo.domain.relationship_dependencies import (
    DependencySource,
    extract_dataset_dependency_edges,
)
from impodo.domain.workspace.destination_matching import (
    DestinationMatchPlan,
    DestinationRelationshipMatch,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.odoo_relationship_compilation import (
    OdooRelationshipCompilationError,
    compile_odoo_relationship_datasets,
)
from impodo.domain.workspace.transfer_order import (
    TransferOrderBlocker,
    TransferOrderDataset,
    TransferOrderDependency,
    TransferOrderPlan,
    TransferOrderWave,
)
from impodo.domain.workspace.workbench import WorkspaceState


class TransferOrderService:
    """Project ready relationship evidence through the canonical scheduler."""

    def build(
        self,
        workspace: WorkspaceState,
        match_plan: DestinationMatchPlan,
        *,
        recorded_by: str,
        relationship_scope: OdooRelationshipScope | None = None,
    ) -> TransferOrderPlan:
        if not workspace.destination_verified:
            raise WorkspaceError("Verify the destination Odoo connection first")
        if (
            workspace.destination_match_plan != match_plan
            or not workspace.destination_match_ready(
                source_selection_hash=match_plan.source_selection_hash,
                source_schema_hash=match_plan.source_schema_hash,
            )
        ):
            raise WorkspaceError("Complete current destination matching first")

        candidate = plan_order_candidate(
            match_plan, relationship_scope=relationship_scope,
        )
        return TransferOrderPlan(
            workspace_id=workspace.workspace_id,
            destination_match_plan_hash=candidate.destination_match_plan_hash,
            source_selection_hash=match_plan.source_selection_hash,
            source_schema_hash=match_plan.source_schema_hash,
            destination_target_hash=match_plan.destination_target_hash,
            datasets=candidate.datasets,
            dependencies=candidate.dependencies,
            waves=candidate.waves,
            blockers=candidate.blockers,
            recorded_at=datetime.now(UTC),
            recorded_by=recorded_by,
        )


@dataclass(frozen=True, slots=True)
class TransferOrderCandidate:
    """Pure dependency projection, without persisted workspace or run authority."""

    destination_match_plan_hash: str
    datasets: tuple[TransferOrderDataset, ...]
    dependencies: tuple[TransferOrderDependency, ...]
    waves: tuple[TransferOrderWave, ...]
    blockers: tuple[TransferOrderBlocker, ...]

    @property
    def ready(self) -> bool:
        """Whether every dataset has a complete, unblocked dependency order."""
        return bool(self.datasets) and not self.blockers and all(
            item.wave is not None for item in self.datasets
        )


def plan_order_candidate(
    match_plan: DestinationMatchPlan,
    *,
    relationship_scope: OdooRelationshipScope | None = None,
) -> TransferOrderCandidate:
    """Project checked matching evidence without publishing an ordinary plan.

    The caller owns admission, workspace and company context authority. This
    projection enforces the same substantive matching readiness requirements
    as the ordinary transfer and does not authorize a review or execution.
    """
    if (
        not match_plan.ready
        or not match_plan.create_field_defaults_complete
        or any(
            item.write_blocking_reasons
            for item in match_plan.model_matches
            if item.destination_create_key_count
        )
    ):
        raise WorkspaceError("Complete current destination matching first")

    models = tuple(sorted(match_plan.model_matches, key=lambda item: item.model))
    nodes = tuple(
        DependencyNode(row_id=item.dataset_id, rank=index)
        for index, item in enumerate(models)
    )
    try:
        compiled_relationships = compile_odoo_relationship_datasets(
            match_plan,
            relationship_scope=relationship_scope,
        )
    except OdooRelationshipCompilationError as error:
        raise WorkspaceError(str(error)) from error
    canonical_edges = extract_dataset_dependency_edges(
        compiled_relationships
    )
    relations_by_identity = {
        (item.dataset_id, item.related_dataset_id, item.field_name): item
        for item in match_plan.relationship_matches
    }
    relation_by_edge: dict[DependencyEdge, DestinationRelationshipMatch] = {}
    incoming_create_by_edge = {}
    edges: list[DependencyEdge] = []
    models_by_dataset = {item.dataset_id: item for item in models}
    for canonical in canonical_edges:
        if canonical.source is not DependencySource.RELATIONSHIP:
            continue
        relation = relations_by_identity.get(
            (
                canonical.owner_dataset,
                canonical.dependency_dataset,
                canonical.target_field,
            )
        )
        if relation is None:
            raise WorkspaceError(
                "Compiled relationship dependency no longer matches destination evidence"
            )
        if relation.incoming_link_count <= 0:
            continue
        edge = DependencyEdge(
            dependency_row_id=canonical.dependency_dataset,
            owner_row_id=canonical.owner_dataset,
            owner_field=canonical.target_field,
            strength=canonical.strength.value,
        )
        owner = models_by_dataset[relation.dataset_id]
        if not (
            owner.hierarchical_identity and owner.dataset_id == relation.related_dataset_id
            and owner.scope_fields[0] == relation.field_name
        ):
            edges.append(edge)
        # A reviewed recursive identity parent's dependency is between
        # rows, not a cycle between datasets. The compiler revalidates
        # the full protected ancestry and its hard row schedule.
        relation_by_edge[edge] = relation
    for decision in match_plan.create_field_decisions:
        if (
            decision.provider_kind != "incoming_reference"
            or not decision.reviewed
            or not decision.source_reference_requires_create
        ):
            continue
        dependency = models_by_dataset.get(decision.source_dataset_id or "")
        owner = models_by_dataset.get(decision.dataset_id)
        if dependency is None or owner is None:
            raise WorkspaceError(
                "A create-only source-record choice no longer matches the selected data"
            )
        edge = DependencyEdge(
            dependency_row_id=dependency.dataset_id,
            owner_row_id=owner.dataset_id,
            owner_field=decision.field_name,
            strength="hard",
        )
        edges.append(edge)
        incoming_create_by_edge[edge] = (decision, owner, dependency)

    schedule = schedule_dependencies(nodes, edges)
    deferred = set(schedule.deferred_edges)
    waves = tuple(
        TransferOrderWave(
            sequence=index,
            dataset_ids=tuple(sorted(dataset_ids)),
        )
        for index, dataset_ids in enumerate(schedule.components, start=1)
    )
    wave_by_dataset = {
        dataset_id: wave.sequence
        for wave in waves
        for dataset_id in wave.dataset_ids
    }
    datasets = tuple(
        TransferOrderDataset(
            dataset_id=item.dataset_id,
            dataset_name=item.dataset_name,
            model=item.model,
            model_label=item.model_label,
            source_row_count=item.source_row_count,
            destination_existing_key_count=item.destination_existing_key_count,
            destination_create_key_count=item.destination_create_key_count,
            wave=wave_by_dataset.get(item.dataset_id),
        )
        for item in models
    )
    relationship_dependencies = (
        TransferOrderDependency(
            owner_dataset_id=relation.dataset_id,
            dependency_dataset_id=relation.related_dataset_id,
            owner_model=relation.model,
            dependency_model=relation.related_model,
            field_name=relation.field_name,
            field_label=relation.field_label,
            kind=relation.kind,
            strength=edge.strength,
            incoming_link_count=relation.incoming_link_count,
            deferred=edge in deferred,
        )
        for edge, relation in relation_by_edge.items()
    )
    create_field_dependencies = (
        TransferOrderDependency(
            owner_dataset_id=owner.dataset_id,
            dependency_dataset_id=dependency.dataset_id,
            owner_model=owner.model,
            dependency_model=dependency.model,
            field_name=decision.field_name,
            field_label=decision.field_label,
            kind="many2one",
            strength="hard",
            incoming_link_count=owner.destination_create_key_count,
            deferred=False,
        )
        for decision, owner, dependency in incoming_create_by_edge.values()
    )
    dependencies = tuple(
        sorted(
            (*relationship_dependencies, *create_field_dependencies),
            key=lambda item: (
                item.owner_model,
                item.field_name,
                item.dependency_model,
            ),
        )
    )
    blockers = tuple(
        sorted(
            (
                TransferOrderBlocker(
                    dataset_id=item.row_id,
                    code=item.code,
                    field_name=item.field,
                    dependency_dataset_id=item.dependency_row_id,
                )
                for item in schedule.blockers
            ),
            key=lambda item: (
                item.dataset_id,
                item.code,
                item.field_name,
                item.dependency_dataset_id,
            ),
        )
    )
    return TransferOrderCandidate(
        destination_match_plan_hash=match_plan.content_hash,
        datasets=datasets,
        dependencies=dependencies,
        waves=waves,
        blockers=blockers,
    )
