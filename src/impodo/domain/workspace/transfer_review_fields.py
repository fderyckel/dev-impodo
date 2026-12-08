"""Derive the common reviewed scalar and relationship write-field scope."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from impodo.domain.workspace.destination_matching import (
    DESTINATION_CREATE_ONLY_HANDLINGS,
    DestinationModelMatch,
)
from impodo.domain.workspace.errors import WorkspaceError


@dataclass(frozen=True, slots=True)
class TransferReviewFieldScope:
    """Exact field candidates for one matched dataset, before row policy."""

    scalar_write_fields: tuple[str, ...]
    relationship_write_fields: tuple[str, ...]


def transfer_review_field_scope(
    match: DestinationModelMatch,
    reviewed_relationship_fields: Iterable[str],
) -> TransferReviewFieldScope:
    """Use the ordinary field-scope semantics before row disposition or approval.

    Group child ownership masks narrow this same scope; they cannot make an
    ordinary excluded, incompatible or hierarchy-identity field writable.
    """
    relationships = set(reviewed_relationship_fields)
    compatible = set(match.compatible_fields)
    if match.hierarchy_updates:
        create_relations = (
            match.minimum_create_relationship_fields
            if match.hierarchy_update_or_create and match.destination_create_key_count
            else ()
        )
        scalar_fields = tuple(sorted(compatible - relationships))
        if (
            (match.hierarchy_update_only and match.destination_create_key_count)
            or not set(scalar_fields) - {*match.key_fields, *match.scope_fields}
            or compatible.intersection(relationships) != set(create_relations)
            or not set(create_relations).issubset(compatible)
        ):
            raise WorkspaceError(
                "Hierarchy updates require reviewed non-identity scalar fields and create-only relationships"
            )
        return TransferReviewFieldScope(scalar_fields, create_relations)
    if match.hierarchical_identity and not match.destination_create_key_count:
        return TransferReviewFieldScope((), ())
    if match.destination_handling in DESTINATION_CREATE_ONLY_HANDLINGS:
        if not match.destination_create_key_count:
            return TransferReviewFieldScope((), ())
        return TransferReviewFieldScope(
            tuple(
                sorted((set(match.minimum_create_fields) & compatible) - relationships)
            ),
            tuple(sorted(set(match.minimum_create_relationship_fields) & compatible)),
        )
    return TransferReviewFieldScope(
        tuple(sorted(compatible - relationships)), tuple(sorted(relationships))
    )
