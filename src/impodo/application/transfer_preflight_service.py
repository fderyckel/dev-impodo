"""Compare a fresh destination read with an exact approved transfer package."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from impodo.domain.odoo_restore import OdooRestorePlan, restore_policy_binding
from impodo.domain.shared.access import ActorIdentity
from impodo.domain.workspace.destination_matching import (
    DESTINATION_CREATE_ONLY_HANDLINGS,
    DESTINATION_NO_WRITE_HANDLINGS,
    DestinationMatchPlan,
    DestinationModelMatch,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.transfer_preflight import (
    TransferPreflightDataset,
    TransferPreflightRelationship,
    TransferPreflightReport,
)
from impodo.domain.workspace.transfer_review import (
    TransferReviewApproval,
    TransferReviewPackage,
)
from impodo.domain.workspace.workbench import WorkspaceState


def transfer_preflight_scope_blockers(
    approved_match: DestinationMatchPlan, fresh_match: DestinationMatchPlan
) -> set[str]:
    """Compare shared row-inclusion, permission and context evidence without approval."""
    blockers: set[str] = set()
    if any(
        item.row_inclusion.mode.value == "matching_rows"
        for plan in (approved_match, fresh_match)
        for item in plan.model_matches
    ) and (
        fresh_match.row_inclusion_scope_hash != approved_match.row_inclusion_scope_hash
        or not fresh_match.row_inclusion_confirmed
    ):
        blockers.add("ROW_INCLUSION_SCOPE_DRIFT")
    if (
        fresh_match.destination_read_permission_hash
        != approved_match.destination_read_permission_hash
    ):
        blockers.add("DESTINATION_PERMISSION_DRIFT")
    if (
        fresh_match.destination_read_context_hash
        != approved_match.destination_read_context_hash
    ):
        blockers.add("DESTINATION_CONTEXT_DRIFT")

    return blockers


class TransferPreflightService:
    """Build aggregate 8A evidence without exposing or changing Odoo data."""

    def build(
        self,
        workspace: WorkspaceState,
        package: TransferReviewPackage,
        approval: TransferReviewApproval,
        approved_match: DestinationMatchPlan,
        fresh_match: DestinationMatchPlan,
        *,
        recorded_by: ActorIdentity,
        restore_plans: Mapping[str, OdooRestorePlan] | None = None,
    ) -> TransferPreflightReport:
        try:
            restore_hash = restore_policy_binding(
                restore_plans, workspace.saved_restore_generation_id,
                required_models=(item.model for item in fresh_match.model_matches if item.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS),
            )
        except ValueError as error:
            raise WorkspaceError(str(error)) from error
        if package.restore_policy_hash != restore_hash:
            raise WorkspaceError("The saved-data field policies changed; rebuild and approve the restore review")
        if (
            workspace.transfer_review_package != package
            or workspace.transfer_review_approval != approval
            or workspace.destination_match_plan != approved_match
            or not workspace.transfer_review_approved(
                source_selection_hash=package.source_selection_hash,
                source_schema_hash=package.source_schema_hash,
            )
        ):
            raise WorkspaceError("Approve the current transfer package first")
        if fresh_match.workspace_id != workspace.workspace_id:
            raise WorkspaceError("The destination preflight changed workspace identity")
        if (
            fresh_match.source_selection_hash != package.source_selection_hash
            or fresh_match.source_schema_hash != package.source_schema_hash
            or fresh_match.destination_target_hash != package.destination_target_hash
            or fresh_match.destination_credential_binding_hash
            != approved_match.destination_credential_binding_hash
            or fresh_match.destination_read_principal_hash
            != approved_match.destination_read_principal_hash
        ):
            raise WorkspaceError(
                "The destination access changed; verify it and rebuild the transfer plan"
            )

        global_blockers = transfer_preflight_scope_blockers(approved_match, fresh_match)

        approved_models = {item.dataset_id: item for item in package.datasets}
        prior_matches = {item.dataset_id: item for item in approved_match.model_matches}
        fresh_matches = {item.dataset_id: item for item in fresh_match.model_matches}
        prior_aliases = {item.dataset_id: item.binding for item in approved_match.identity_alias_bindings}
        fresh_aliases = {item.dataset_id: item.binding for item in fresh_match.identity_alias_bindings}
        prior_create_fields: dict[str, tuple] = {}
        fresh_create_fields: dict[str, tuple] = {}
        for decision in approved_match.create_field_decisions:
            prior_create_fields.setdefault(decision.model, ())
            prior_create_fields[decision.model] += (decision,)
        for decision in fresh_match.create_field_decisions:
            fresh_create_fields.setdefault(decision.model, ())
            fresh_create_fields[decision.model] += (decision,)
        if set(approved_models) != set(fresh_matches):
            global_blockers.add("DESTINATION_MODEL_SCOPE_DRIFT")

        datasets: list[TransferPreflightDataset] = []
        for item in package.datasets:
            prior = prior_matches.get(item.dataset_id)
            fresh = fresh_matches.get(item.dataset_id)
            blockers: set[str] = set()
            approved_fields = tuple(
                sorted(item.scalar_write_fields + item.relationship_write_fields)
            )
            if prior is None or fresh is None:
                blockers.add("DESTINATION_MODEL_SCOPE_DRIFT")
            else:
                blockers.update(fresh.blocking_reasons)
                alias = fresh_aliases.get(item.dataset_id)
                if (
                    alias != prior_aliases.get(item.dataset_id)
                    or item.identity_alias_binding_hash != (alias.content_hash if alias is not None else "")
                    or item.identity_alias_count != (alias.alias_count if alias is not None else 0)
                ):
                    blockers.add("DESTINATION_IDENTITY_ALIAS_DRIFT")
                if (
                    fresh.model != item.model
                    or fresh.key_field != item.key_field
                    or fresh.key_fields != item.key_fields
                    or fresh.scope_fields != item.scope_fields
                    or fresh.scope_dataset_ids != item.scope_dataset_ids
                    or fresh.scope_fields != prior.scope_fields
                    or fresh.scope_dataset_ids != prior.scope_dataset_ids
                    or fresh.source_column_key != prior.source_column_key
                    or fresh.source_column_keys != prior.source_column_keys
                    or fresh.source_row_count != item.source_row_count
                    or fresh.source_distinct_key_count != prior.source_distinct_key_count
                    or fresh.hierarchy_update_only != prior.hierarchy_update_only
                    or item.hierarchy_update_only != fresh.hierarchy_update_only
                    or fresh.hierarchy_update_or_create != prior.hierarchy_update_or_create
                    or item.hierarchy_update_or_create != fresh.hierarchy_update_or_create
                ):
                    blockers.add("DESTINATION_MATCH_KEY_DRIFT")
                if (
                    fresh.destination_existing_key_count
                    != item.destination_existing_record_count
                    or fresh.destination_create_key_count
                    != item.destination_create_record_count
                ):
                    blockers.add("DESTINATION_RECORD_CLASSIFICATION_DRIFT")
                if (
                    fresh.destination_key_binding_hash
                    != prior.destination_key_binding_hash
                ):
                    blockers.add("DESTINATION_RECORD_IDENTITY_DRIFT")
                observed_write_fields = _effective_write_fields(fresh, (restore_plans or {}).get(item.model))
                if observed_write_fields != approved_fields:
                    blockers.add("DESTINATION_FIELD_SCOPE_DRIFT")
                will_write = (
                    item.destination_create_record_count > 0
                    or (
                        (item.model_policy == "upsert" or item.hierarchy_update_or_create)
                        and item.destination_existing_record_count > 0
                    )
                )
                if will_write:
                    blockers.update(fresh.write_blocking_reasons)
                if (
                    item.destination_create_record_count > 0
                    and (
                        fresh.unresolved_create_fields
                        != prior.unresolved_create_fields
                        or fresh_create_fields.get(item.model, ())
                        != prior_create_fields.get(item.model, ())
                    )
                ):
                    blockers.add("DESTINATION_CREATE_FIELD_DRIFT")
            datasets.append(
                TransferPreflightDataset(
                    dataset_id=item.dataset_id,
                    dataset_name=item.dataset_name,
                    model=item.model,
                    model_label=item.model_label,
                    key_field=item.key_field,
                    source_row_count=item.source_row_count,
                    approved_existing_record_count=(
                        item.destination_existing_record_count
                    ),
                    approved_create_record_count=item.destination_create_record_count,
                    observed_existing_record_count=(
                        fresh.destination_existing_key_count if fresh else 0
                    ),
                    observed_create_record_count=(
                        fresh.destination_create_key_count if fresh else 0
                    ),
                    approved_key_binding_hash=(
                        prior.destination_key_binding_hash
                        if prior is not None
                        else approved_match.destination_record_snapshot_hash
                    ),
                    observed_key_binding_hash=(
                        fresh.destination_key_binding_hash
                        if fresh is not None
                        else fresh_match.destination_record_snapshot_hash
                    ),
                    approved_write_fields=approved_fields,
                    observed_compatible_fields=(
                        _effective_write_fields(fresh, (restore_plans or {}).get(item.model))
                        if fresh
                        else ()
                    ),
                    blocker_codes=tuple(sorted(blockers)),
                )
            )

        fresh_relations = {
            (item.dataset_id, _restored_field_name((restore_plans or {}).get(item.model), item.field_name)): item
            for item in fresh_match.relationship_matches
        }
        approved_relation_keys = {
            (item.owner_dataset_id, item.field_name) for item in package.relationships
        }
        create_only_dataset_ids = {
            item.dataset_id
            for item in fresh_match.model_matches
            if item.destination_handling in DESTINATION_CREATE_ONLY_HANDLINGS
        }
        hierarchy_dataset_ids = {
            item.dataset_id for item in package.datasets if item.hierarchical_identity
        }
        # Every hierarchy-owned relationship contributes protected evidence.
        # Check the entire read scope, including links outside approved writes;
        # approved minimum-create links are also compared below.
        prior_hierarchy_relations = {
            (item.dataset_id, item.field_name): item
            for item in approved_match.relationship_matches
            if item.dataset_id in hierarchy_dataset_ids
        }
        fresh_hierarchy_relations = {
            key: item for key, item in fresh_relations.items()
            if key[0] in hierarchy_dataset_ids
        }
        unexpected_relationships = set(fresh_relations) - approved_relation_keys
        if (
            not approved_relation_keys.issubset(fresh_relations)
            or prior_hierarchy_relations != fresh_hierarchy_relations
            or any(
                dataset_id not in create_only_dataset_ids | hierarchy_dataset_ids
                for dataset_id, _field_name in unexpected_relationships
            )
        ):
            global_blockers.add("DESTINATION_RELATIONSHIP_SCOPE_DRIFT")
        relationships: list[TransferPreflightRelationship] = []
        for item in package.relationships:
            fresh = fresh_relations.get((item.owner_dataset_id, item.field_name))
            relationship_blockers: set[str] = set()
            if fresh is None:
                relationship_blockers.add("DESTINATION_RELATIONSHIP_SCOPE_DRIFT")
            else:
                relationship_blockers.update(fresh.blocking_reasons)
                if (
                    fresh.model != item.owner_model
                    or fresh.related_dataset_id != item.related_dataset_id
                    or fresh.related_model != item.related_model
                    or fresh.related_key_fields != item.related_key_fields
                    or fresh.kind != item.kind
                    or fresh.operation != item.operation
                    or fresh.inverse_field != item.inverse_field
                    or fresh.required != item.required
                ):
                    relationship_blockers.add("DESTINATION_RELATIONSHIP_SCOPE_DRIFT")
                if (
                    fresh.source_link_count != item.source_link_count
                    or fresh.destination_reused_link_count
                    != item.destination_reused_link_count
                    or fresh.incoming_link_count != item.incoming_link_count
                ):
                    relationship_blockers.add(
                        "DESTINATION_RELATIONSHIP_RESOLUTION_DRIFT"
                    )
            relationships.append(
                TransferPreflightRelationship(
                    owner_dataset_id=item.owner_dataset_id,
                    owner_model=item.owner_model,
                    field_name=item.field_name,
                    related_dataset_id=item.related_dataset_id,
                    related_model=item.related_model,
                    kind=item.kind,
                    operation=item.operation,
                    phase=item.phase,
                    approved_link_count=item.source_link_count,
                    approved_reused_link_count=(
                        item.destination_reused_link_count
                    ),
                    approved_incoming_link_count=item.incoming_link_count,
                    observed_link_count=fresh.source_link_count if fresh else 0,
                    observed_reused_link_count=(
                        fresh.destination_reused_link_count if fresh else 0
                    ),
                    observed_incoming_link_count=(
                        fresh.incoming_link_count if fresh else 0
                    ),
                    blocker_codes=tuple(sorted(relationship_blockers)),
                )
            )

        return TransferPreflightReport(
            workspace_id=workspace.workspace_id,
            review_package_hash=package.content_hash,
            review_approval_hash=approval.content_hash,
            approved_match_plan_hash=approved_match.content_hash,
            fresh_match_plan_hash=fresh_match.content_hash,
            source_selection_hash=package.source_selection_hash,
            source_schema_hash=package.source_schema_hash,
            destination_target_hash=fresh_match.destination_target_hash,
            destination_credential_binding_hash=(
                fresh_match.destination_credential_binding_hash
            ),
            destination_read_principal_hash=(
                fresh_match.destination_read_principal_hash
            ),
            approved_permission_hash=approved_match.destination_read_permission_hash,
            observed_permission_hash=fresh_match.destination_read_permission_hash,
            approved_context_hash=approved_match.destination_read_context_hash,
            observed_context_hash=fresh_match.destination_read_context_hash,
            destination_schema_snapshot_hash=(
                fresh_match.destination_schema_snapshot_hash
            ),
            destination_record_snapshot_hash=(
                fresh_match.destination_record_snapshot_hash
            ),
            datasets=tuple(sorted(datasets, key=lambda current: current.model)),
            relationships=tuple(
                sorted(
                    relationships,
                    key=lambda current: (current.owner_model, current.field_name),
                )
            ),
            recorded_at=datetime.now(UTC),
            recorded_by=recorded_by,
            blocker_codes=tuple(sorted(global_blockers)),
        )


def _restored_field_name(plan: OdooRestorePlan | None, name: str) -> str:
    if plan is None:
        return name
    return next((field.destination.name for field in plan.fields if field.source.name == name), name)


def _effective_write_fields(item: DestinationModelMatch, plan: OdooRestorePlan | None = None) -> tuple[str, ...]:
    """Return the exact fields the approved model policy could write."""

    if item.hierarchical_identity and not item.hierarchy_updates and not item.destination_create_key_count:
        return ()
    if item.destination_handling not in DESTINATION_CREATE_ONLY_HANDLINGS:
        return tuple(sorted(_restored_field_name(plan, name) for name in item.compatible_fields))
    if not item.destination_create_key_count:
        return ()
    return tuple(
        sorted(
            (
                {_restored_field_name(plan, name) for name in item.minimum_create_fields}
                | {_restored_field_name(plan, name) for name in item.minimum_create_relationship_fields}
            )
            & {_restored_field_name(plan, name) for name in item.compatible_fields}
        )
    )
