"""Protected transient row decisions from the shared destination matcher."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.project.foundation import require_hash
from impodo.domain.serialization import CanonicalJsonObjectHasher, canonical_json


def protected_matching_origins_hash(
    origins: Mapping[str, tuple[OdooOriginBatch, ...]],
) -> str:
    """Bind exact protected origin pages with a single bounded aggregate digest.

    Dataset and page boundaries, row order, IDs, timestamps and relation
    columns enter the digest; no raw values or per-row signatures are kept.
    Encode one row at a time rather than materializing the complete source.
    """
    hasher = CanonicalJsonObjectHasher()
    hasher.add_value("contract_version", 1)
    hasher.start_array("origins")
    for dataset_id, batches in sorted(origins.items()):
        hasher.add_encoded_array_item(
            canonical_json(("dataset", dataset_id, len(batches)))
        )
        for batch in batches:
            hasher.add_encoded_array_item(
                canonical_json(
                    (
                        "page",
                        batch.first_row_ordinal,
                        batch.row_count,
                        tuple(
                            (column.field_name, column.kind, column.relation_model)
                            for column in batch.relationships
                        ),
                    )
                )
            )
            for offset, record_id in enumerate(batch.odoo_ids):
                hasher.add_encoded_array_item(
                    canonical_json(
                        (
                            "row",
                            record_id,
                            batch.write_dates[offset],
                            tuple(
                                column.values[offset] for column in batch.relationships
                            ),
                        )
                    )
                )
    hasher.end_array()
    return hasher.finish()


class DestinationIdentityStatus(StrEnum):
    """Separate source identity issues from the exact target read outcome."""

    OMITTED = "OMITTED"
    SOURCE_BLANK = "SOURCE_BLANK"
    SOURCE_DUPLICATE = "SOURCE_DUPLICATE"
    TARGET_MISSING = "TARGET_MISSING"
    TARGET_AMBIGUOUS = "TARGET_AMBIGUOUS"
    TARGET_UNRESOLVED = "TARGET_UNRESOLVED"
    TARGET_UNIQUE = "TARGET_UNIQUE"


@dataclass(frozen=True, slots=True)
class DestinationIdentityRowEvidence:
    """One context-local source position with only a proven unique target ID.

    Raw business keys and destination identifiers are protected planning data.
    This result is not a portable match plan or execution authority.
    """

    source_row_number: int
    status: DestinationIdentityStatus
    source_token: str = field(repr=False)
    target_id: int | None = field(repr=False)

    def __post_init__(self) -> None:
        if type(self.source_row_number) is not int or self.source_row_number < 1:
            raise ValueError("Source identity evidence row position is invalid")
        if not isinstance(self.status, DestinationIdentityStatus) or not isinstance(
            self.source_token, str
        ):
            raise TypeError("Source identity evidence is invalid")
        if bool(self.source_token) == (
            self.status
            in (
                DestinationIdentityStatus.OMITTED,
                DestinationIdentityStatus.SOURCE_BLANK,
            )
        ):
            raise ValueError("Source identity evidence has inconsistent key coverage")
        if self.status is DestinationIdentityStatus.TARGET_UNIQUE:
            if type(self.target_id) is not int or self.target_id <= 0:
                raise ValueError(
                    "Unique destination identity evidence requires a target"
                )
        elif self.target_id is not None:
            raise ValueError("Unresolved identity evidence must not select a target")


@dataclass(frozen=True, slots=True)
class DestinationModelIdentityEvidence:
    """Complete context-local row positions for one reviewed model dataset."""

    dataset_id: str
    model: str
    rows: tuple[DestinationIdentityRowEvidence, ...] = field(repr=False)

    def __post_init__(self) -> None:
        if (
            not self.dataset_id.strip()
            or not self.model.strip()
            or any(
                row.source_row_number != ordinal
                for ordinal, row in enumerate(self.rows, 1)
            )
        ):
            raise ValueError("Destination identity model evidence is incomplete")


@dataclass(frozen=True, slots=True)
class DestinationMatchIdentityEvidence:
    """Transient protected row decisions bound to the exact completed match plan."""

    plan_hash: str
    destination_binding_hash: str
    models: tuple[DestinationModelIdentityEvidence, ...] = field(repr=False)
    source_origins_hash: str
    relationship_scope_hash: str | None

    def __post_init__(self) -> None:
        require_hash(self.plan_hash, "destination match plan hash")
        require_hash(self.destination_binding_hash, "destination database binding hash")
        require_hash(self.source_origins_hash, "protected source origins hash")
        if self.relationship_scope_hash is not None:
            require_hash(self.relationship_scope_hash, "relationship scope hash")
        names = tuple(model.model for model in self.models)
        ids = tuple(model.dataset_id for model in self.models)
        if not names or names != tuple(sorted(set(names))) or len(ids) != len(set(ids)):
            raise ValueError("Destination identity model set is incomplete")
