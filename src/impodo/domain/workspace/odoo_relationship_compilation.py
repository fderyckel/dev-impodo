"""Compile reviewed Odoo transfer links into canonical relationship meaning.

Stage 2 records why a source relationship is in scope.  Stage 4 supplies the
portable business key and the destination create-or-reuse policy.  Neither
stage can produce a complete relationship resolver alone, so this module joins
their immutable evidence without inventing a second relationship language.

The resulting ``DatasetMapping`` values are a semantic projection.  Protected
source Odoo identifiers are still resolved through the captured relationship
crosswalk; ``source_column_keys`` describe the portable business-key values
produced by that crosswalk, not numeric Odoo IDs.

Reviewed identity aliases remain protected crosswalk evidence. This projection
describes their effective destination key fields for dependency scheduling; it
does not independently evaluate the original frozen rows or publish raw aliases.
"""

from __future__ import annotations

from impodo.domain.mapping.contracts import (
    CategoricalCoveragePolicy,
    DatasetMapping,
    IdentityComponentMapping,
    IdentityNullPolicy,
    MappingTargetMode,
    ReferenceKeyMapping,
    RelationshipMapping,
    RelationshipResolver,
    ResolverOrigin,
)
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)

from .destination_matching import (
    DESTINATION_CREATE_ONLY_HANDLINGS,
    DESTINATION_NO_WRITE_HANDLINGS,
    DestinationMatchPlan,
    DestinationModelMatch,
    DestinationRelationshipMatch,
    resolver_origin_for_destination_handling,
)


class OdooRelationshipCompilationError(ValueError):
    """Raised when Stage 2 and Stage 4 relationship evidence cannot align."""


def compile_odoo_relationship_datasets(
    plan: DestinationMatchPlan,
    *,
    relationship_scope: OdooRelationshipScope | None = None,
) -> tuple[DatasetMapping, ...]:
    """Project one destination match plan into canonical dataset mappings.

    Destination matching is the first point where the related dataset's
    reviewed business key is known.  A transfer-capable related model therefore
    becomes ``TARGET_THEN_DATASET``; either no-write destination policy becomes
    ``TARGET_CATALOG``.  When Stage 2 evidence is available, every non-self
    relationship must be backed by its exact saved edge decision or by the
    saved inverse one-to-many edge that selected the child records.
    """

    models_by_dataset = {item.dataset_id: item for item in plan.model_matches}
    if len(models_by_dataset) != len(plan.model_matches):
        raise OdooRelationshipCompilationError(
            "Destination matching contains duplicate Odoo datasets"
        )
    decisions = (
        {item.identity: item for item in relationship_scope.decisions}
        if relationship_scope is not None
        else {}
    )
    relationships_by_owner: dict[str, list[RelationshipMapping]] = {
        item.dataset_id: [] for item in plan.model_matches
    }
    for relationship in plan.relationship_matches:
        owner = models_by_dataset.get(relationship.dataset_id)
        related = models_by_dataset.get(relationship.related_dataset_id)
        if owner is None or related is None:
            raise OdooRelationshipCompilationError(
                "A destination relationship refers to an unknown Odoo dataset"
            )
        _validate_relationship_identity(relationship, owner, related)
        if relationship_scope is not None:
            decision = _relationship_scope_decision(relationship, decisions)
            if decision is None and relationship.model != relationship.related_model:
                raise OdooRelationshipCompilationError(
                    "Review the source relationship scope for "
                    f"{relationship.model}.{relationship.field_name}"
                )
            if (
                decision is not None
                and decision.action not in {
                    OdooRelationshipCaptureAction.CAPTURE_LINKED,
                    OdooRelationshipCaptureAction.MATCH_EXISTING,
                    OdooRelationshipCaptureAction.PRESERVE_LINKED,
                }
            ):
                raise OdooRelationshipCompilationError(
                    "The saved source relationship decision does not include "
                    f"{decision.source_model}.{decision.field_name}"
                )
            if (
                decision is not None
                and decision.action
                is OdooRelationshipCaptureAction.MATCH_EXISTING
                and decision.relation_model == related.model
                and related.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS
            ):
                raise OdooRelationshipCompilationError(
                    "The saved source relationship requires existing destination "
                    f"records for {related.model}; destination writes are not allowed"
                )
            if (
                decision is not None
                and decision.action
                is OdooRelationshipCaptureAction.PRESERVE_LINKED
                and decision.relation_model == related.model
                and related.destination_handling not in DESTINATION_CREATE_ONLY_HANDLINGS
            ):
                raise OdooRelationshipCompilationError(
                    "The saved source relationship requires reuse-or-create-minimum "
                    f"handling for {related.model}"
                )
        if not owner.hierarchy_updates or (
            owner.hierarchy_update_or_create
            and owner.destination_create_key_count
            and relationship.field_name in owner.minimum_create_relationship_fields
        ):
            relationships_by_owner[owner.dataset_id].append(
                _compile_relationship(relationship, owner, related, models_by_dataset)
            )

    return tuple(
        DatasetMapping(
            dataset_id=item.dataset_id,
            target_model=item.model,
            mode=(
                MappingTargetMode.UPDATE
                if item.hierarchy_updates and not item.destination_create_key_count
                else MappingTargetMode.UPSERT
                if item.hierarchy_update_or_create
                else MappingTargetMode.REFERENCE
                if item.hierarchical_identity and not item.destination_create_key_count
                else MappingTargetMode.UPSERT
                if item.destination_handling == "transfer"
                else MappingTargetMode.CREATE
                if item.destination_handling in DESTINATION_CREATE_ONLY_HANDLINGS
                else MappingTargetMode.REFERENCE
            ),
            on_existing=(
                "unchanged"
                if item.destination_handling in DESTINATION_CREATE_ONLY_HANDLINGS
                and (not item.hierarchical_identity or item.destination_create_key_count)
                else None
            ),
            source_identity_column_keys=item.source_column_keys,
            target_identity=tuple(
                IdentityComponentMapping((source,), (target,))
                for source, target in zip(item.source_column_keys, item.key_fields, strict=True)
            ) if item.scope_fields else (),
            target_scope=tuple(
                IdentityComponentMapping(
                    source_column_keys=models_by_dataset[parent_id].source_column_keys,
                    target_fields=(field,),
                    null_policy=(
                        IdentityNullPolicy.OPTIONAL_SCOPE_NULL
                        if item.hierarchical_identity else IdentityNullPolicy.REJECT
                    ),
                    blank_source_column_key=(
                        models_by_dataset[parent_id].source_column_keys[0]
                        if item.hierarchical_identity else None
                    ),
                    resolver=RelationshipResolver(
                        origin=(
                            _relationship_origin(item)
                            if item.hierarchical_identity and parent_id == item.dataset_id
                            else ResolverOrigin.TARGET_CATALOG
                        ),
                        dataset_id=(
                            parent_id if item.hierarchical_identity and parent_id == item.dataset_id
                            and _relationship_origin(item) is ResolverOrigin.TARGET_THEN_DATASET else None
                        ),
                        model=models_by_dataset[parent_id].model,
                        key_mappings=tuple(
                            ReferenceKeyMapping(source, target)
                            for source, target in zip(models_by_dataset[parent_id].source_column_keys, models_by_dataset[parent_id].key_fields, strict=True)
                        ),
                    ),
                )
                for field, parent_id in zip(item.scope_fields, item.scope_dataset_ids, strict=True)
            ),
            relationships=tuple(
                sorted(
                    relationships_by_owner[item.dataset_id],
                    key=lambda relation: relation.target_field,
                )
            ),
        )
        for item in sorted(plan.model_matches, key=lambda model: model.dataset_id)
    )


def _compile_relationship(
    relationship: DestinationRelationshipMatch,
    owner: DestinationModelMatch,
    related: DestinationModelMatch,
    models_by_dataset: dict[str, DestinationModelMatch],
) -> RelationshipMapping:
    origin = _relationship_origin(related)
    if (
        origin is ResolverOrigin.TARGET_CATALOG
        and relationship.incoming_link_count
    ):
        raise OdooRelationshipCompilationError(
            "A destination-only relationship cannot require an incoming record"
        )
    if relationship.kind == "many2many" and len(related.key_fields) != 1:
        raise OdooRelationshipCompilationError(
            "A many-to-many Odoo relationship currently requires one reviewed "
            f"business-key field for {related.model}"
        )
    key_mappings = tuple(
        ReferenceKeyMapping(
            source_column_key=source_column_key,
            target_field=target_field,
        )
        for source_column_key, target_field in zip(
            related.source_column_keys,
            related.key_fields,
            strict=True,
        )
    )
    # The protected relationship crosswalk supplies the nested parent and optional
    # explicitly empty scope when resolving an admitted hierarchy. The dependency
    # projection retains those target fields and reviewed lookup meaning.
    scope_mappings = (
        tuple(
            ReferenceKeyMapping(models_by_dataset[scope_dataset].source_column_keys[0], field)
            for field, scope_dataset in zip(related.scope_fields, related.scope_dataset_ids, strict=True)
        )
        if related.hierarchical_identity
        else ()
    )
    return RelationshipMapping(
        target_field=relationship.field_name,
        kind=relationship.kind,
        source_column_keys=related.source_column_keys,
        resolver=RelationshipResolver(
            origin=origin,
            dataset_id=(
                related.dataset_id
                if origin is ResolverOrigin.TARGET_THEN_DATASET
                else None
            ),
            model=related.model,
            key_mappings=key_mappings,
            scope_mappings=scope_mappings,
        ),
        required=relationship.required,
        required_on_create=(
            relationship.required or (
                owner.hierarchical_identity and relationship.field_name == owner.scope_fields[0]
                and owner.dataset_id == related.dataset_id and bool(owner.destination_create_key_count)
            ) or (
                relationship.field_name in owner.scope_fields
                and bool(relationship.incoming_link_count)
            )
        ),
        operation="replace",
        categorical_policy=CategoricalCoveragePolicy.EXACT_BUSINESS_KEY,
    )


def _relationship_origin(related: DestinationModelMatch) -> ResolverOrigin:
    """An entirely matched hierarchy needs no incoming write capability."""

    if related.hierarchical_identity and not related.destination_create_key_count:
        return ResolverOrigin.TARGET_CATALOG
    return resolver_origin_for_destination_handling(related.destination_handling)


def _relationship_scope_decision(
    relationship: DestinationRelationshipMatch,
    decisions: dict[tuple[str, str], OdooRelationshipScopeDecision],
) -> OdooRelationshipScopeDecision | None:
    direct = decisions.get((relationship.model, relationship.field_name))
    if direct is not None:
        if direct.relation_model != relationship.related_model:
            raise OdooRelationshipCompilationError(
                "The saved source relationship model changed for "
                f"{relationship.model}.{relationship.field_name}"
            )
        return direct
    if relationship.inverse_field is None:
        return None
    inverse = decisions.get(
        (relationship.related_model, relationship.inverse_field)
    )
    if inverse is not None and inverse.relation_model != relationship.model:
        raise OdooRelationshipCompilationError(
            "The saved inverse source relationship model changed for "
            f"{relationship.related_model}.{relationship.inverse_field}"
        )
    return inverse


def _validate_relationship_identity(
    relationship: DestinationRelationshipMatch,
    owner: DestinationModelMatch,
    related: DestinationModelMatch,
) -> None:
    if (
        relationship.model != owner.model
        or relationship.dataset_name != owner.dataset_name
        or relationship.related_model != related.model
        or relationship.related_dataset_name != related.dataset_name
        or relationship.related_key_fields != related.key_fields
    ):
        raise OdooRelationshipCompilationError(
            "Destination relationship identity does not match its Odoo datasets"
        )


__all__ = [
    "OdooRelationshipCompilationError",
    "compile_odoo_relationship_datasets",
]
