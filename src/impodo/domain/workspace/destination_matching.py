"""Destination-aware matching evidence for Odoo-to-Odoo transfers.

The current plan stores portable technical names, aggregate counts, and
one-way snapshot hashes. Raw source values and destination numeric identifiers
remain inside their protected read boundaries.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, replace
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from math import isfinite
from typing import Any
from uuid import UUID, uuid4

from impodo.domain.mapping.contracts import (
    ResolverOrigin,
    RowInclusionMode,
    RowInclusionPolicy,
    row_inclusion_policy_from_dict,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.workspace.hierarchical_transfer_identity import (
    is_hierarchical_identity_scope,
)
from impodo.domain.workspace.transfer_identity_aliases import (
    DestinationIdentityAliasBinding,
    DestinationIdentityAliasEvidence,
)

DESTINATION_MATCH_CONTRACT_VERSION = 18
DESTINATION_HIERARCHY_UPDATE_HANDLING = "update_existing_hierarchy"
DESTINATION_HIERARCHY_UPSERT_HANDLING = "update_or_create_hierarchy"
DESTINATION_HIERARCHY_UPDATE_HANDLINGS = frozenset(
    {DESTINATION_HIERARCHY_UPDATE_HANDLING, DESTINATION_HIERARCHY_UPSERT_HANDLING}
)
DESTINATION_HANDLINGS = frozenset(
    {"transfer", "reuse_or_create", "reuse_only", "reference_only"}
) | DESTINATION_HIERARCHY_UPDATE_HANDLINGS
DESTINATION_NO_WRITE_HANDLINGS = frozenset(
    {"reuse_only", "reference_only"}
)
DESTINATION_CREATE_ONLY_HANDLINGS = frozenset({"reuse_or_create"})
_HASH = re.compile(r"sha256:[0-9a-f]{64}")
_TECHNICAL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")

# Integer and floating-point values have different destination validation rules,
# so the domain contract keeps both explicit even though static typing subsumes
# ``int`` under ``float``.
type _FixedCreateValue = bool | int | float | str | None


class RetiredDestinationMatchPlanError(ValueError):
    """Require fresh derived matching while retaining the immutable source."""

    def __init__(self) -> None:
        super().__init__(
            "This saved destination check uses a retired format. Check the destination "
            "again, then rebuild and approve the transfer review. The frozen source data is unchanged."
        )


def _require_current_match_format(version: object) -> None:
    """Distinguish retired derived evidence from unsupported or invalid input."""

    if type(version) is int and 0 < version < DESTINATION_MATCH_CONTRACT_VERSION:
        raise RetiredDestinationMatchPlanError()
    if type(version) is not int or version != DESTINATION_MATCH_CONTRACT_VERSION:
        raise ValueError("Destination matching format is unsupported or invalid")


def resolver_origin_for_destination_handling(
    destination_handling: str,
) -> ResolverOrigin:
    """Translate Odoo transfer handling into the canonical resolver meaning."""

    if destination_handling not in DESTINATION_HANDLINGS:
        raise ValueError("Destination handling is invalid")
    if destination_handling in {"transfer", "reuse_or_create", DESTINATION_HIERARCHY_UPSERT_HANDLING}:
        return ResolverOrigin.TARGET_THEN_DATASET
    return ResolverOrigin.TARGET_CATALOG


@dataclass(frozen=True, slots=True)
class DestinationCreateFieldDecision:
    """Value-safe handling for one required destination create field."""

    dataset_id: str
    model: str
    model_label: str
    field_name: str
    field_label: str
    field_type: str
    provider_kind: str
    decision_kind: str
    reason: str
    field_contract_hash: str
    value_hash: str
    reviewed: bool = False
    source_field_name: str | None = None
    related_model: str | None = None
    related_identity_fields: tuple[str, ...] = ()
    source_dataset_id: str | None = None
    source_reference_requires_create: bool | None = None

    def __post_init__(self) -> None:
        if any(
            not value.strip()
            for value in (
                self.dataset_id,
                self.model,
                self.model_label,
                self.field_name,
                self.field_label,
                self.field_type,
                self.reason,
            )
        ):
            raise ValueError("Destination create-field decision is incomplete")
        if (
            _TECHNICAL_NAME.fullmatch(self.model) is None
            or _TECHNICAL_NAME.fullmatch(self.field_name) is None
            or self.provider_kind not in {
                "odoo_default", "fixed_value", "source_field",
                "existing_reference", "incoming_reference",
            }
            or self.decision_kind not in {"automatic", "review"}
            or any(
                _HASH.fullmatch(value) is None
                for value in (self.field_contract_hash, self.value_hash)
            )
            or not isinstance(self.reviewed, bool)
            or (self.decision_kind == "automatic" and not self.reviewed)
            or (
                self.provider_kind == "source_field"
                and (
                    self.source_field_name is None
                    or _TECHNICAL_NAME.fullmatch(self.source_field_name) is None
                )
            )
            or (
                self.provider_kind != "source_field"
                and self.source_field_name is not None
            )
            or (
                self.field_type == "many2one"
                and (
                    self.provider_kind not in {
                        "odoo_default", "existing_reference", "incoming_reference"
                    }
                    or self.related_model is None
                    or _TECHNICAL_NAME.fullmatch(self.related_model) is None
                    or (
                        self.provider_kind in {
                            "existing_reference", "incoming_reference"
                        }
                        and not self.related_identity_fields
                    )
                    or any(
                        _TECHNICAL_NAME.fullmatch(name) is None
                        for name in self.related_identity_fields
                    )
                )
            )
            or (
                self.field_type != "many2one"
                and (self.related_model is not None or self.related_identity_fields)
            )
            or (
                self.provider_kind == "incoming_reference"
                and (
                    self.source_dataset_id is None
                    or not self.source_dataset_id.strip()
                )
            )
            or (
                self.provider_kind != "incoming_reference"
                and self.source_dataset_id is not None
            )
            or (
                self.provider_kind == "incoming_reference"
                and not isinstance(self.source_reference_requires_create, bool)
            )
            or (
                self.provider_kind != "incoming_reference"
                and self.source_reference_requires_create is not None
            )
        ):
            raise ValueError("Destination create-field decision is invalid")

    @property
    def key(self) -> tuple[str, str]:
        return self.model, self.field_name


@dataclass(frozen=True, slots=True)
class DestinationCreateReferenceCandidate:
    """One encrypted, uniquely identified destination record choice."""

    choice_hash: str
    related_model: str
    identity_fields: tuple[str, ...]
    identity: tuple[bool | int | float | str, ...]
    display_value: str
    odoo_id: int
    target_binding_hash: str

    def __post_init__(self) -> None:
        if (
            _HASH.fullmatch(self.choice_hash) is None
            or _HASH.fullmatch(self.target_binding_hash) is None
            or _TECHNICAL_NAME.fullmatch(self.related_model) is None
            or not self.identity_fields
            or len(self.identity_fields) != len(self.identity)
            or any(
                _TECHNICAL_NAME.fullmatch(name) is None for name in self.identity_fields
            )
            or any(value is None for value in self.identity)
            or not self.display_value.strip()
            or type(self.odoo_id) is not int
            or self.odoo_id <= 0
        ):
            raise ValueError("Destination create-field reference choice is invalid")


@dataclass(frozen=True, slots=True)
class DestinationCreateIncomingReferenceCandidate:
    """One encrypted source record choice from another selected dataset."""

    choice_hash: str
    source_dataset_id: str
    source_dataset_name: str
    related_model: str
    identity_fields: tuple[str, ...]
    identity: tuple[bool | int | float | str, ...]
    display_value: str
    requires_create: bool
    target_binding_hash: str = ""

    def __post_init__(self) -> None:
        if (
            _HASH.fullmatch(self.choice_hash) is None
            or not self.source_dataset_id.strip()
            or not self.source_dataset_name.strip()
            or _TECHNICAL_NAME.fullmatch(self.related_model) is None
            or not self.identity_fields
            or len(self.identity_fields) != len(self.identity)
            or any(
                _TECHNICAL_NAME.fullmatch(name) is None
                for name in self.identity_fields
            )
            or any(value is None for value in self.identity)
            or not self.display_value.strip()
            or not isinstance(self.requires_create, bool)
            or (self.requires_create and self.target_binding_hash)
            or (
                not self.requires_create
                and _HASH.fullmatch(self.target_binding_hash) is None
            )
        ):
            raise ValueError("Destination create-field incoming choice is invalid")


@dataclass(frozen=True, slots=True)
class DestinationCreateFieldEvidenceValue:
    """Protected provider evidence or one unresolved create-field choice."""

    dataset_id: str
    model: str
    field_name: str
    field_type: str
    value: _FixedCreateValue
    display_value: str
    field_contract_hash: str
    value_hash: str
    field_label: str = ""
    provider_kind: str = "odoo_default"
    source_field_name: str | None = None
    source_candidates: tuple[tuple[str, str], ...] = ()
    selection: tuple[tuple[str, str], ...] = ()
    reference_candidates: tuple[DestinationCreateReferenceCandidate, ...] = ()
    incoming_reference_candidates: tuple[
        DestinationCreateIncomingReferenceCandidate, ...
    ] = ()
    incoming_reference_choice_hash: str | None = None

    def __post_init__(self) -> None:
        if any(
            not value.strip()
            for value in (
                self.dataset_id,
                self.model,
                self.field_name,
                self.field_type,
            )
        ):
            raise ValueError("Destination create-field evidence is incomplete")
        if (
            _TECHNICAL_NAME.fullmatch(self.model) is None
            or _TECHNICAL_NAME.fullmatch(self.field_name) is None
            or any(
                _HASH.fullmatch(value) is None
                for value in (self.field_contract_hash, self.value_hash)
            )
            or isinstance(self.value, (dict, list, tuple))
            or self.provider_kind
            not in {
                "unresolved", "odoo_default", "fixed_value", "source_field",
                "existing_reference", "incoming_reference",
            }
            or (
                self.provider_kind in {
                    "odoo_default", "fixed_value", "existing_reference"
                }
                and self.value is None
            )
            or (self.provider_kind == "unresolved" and self.value is not None)
            or (
                self.provider_kind == "incoming_reference"
                and self.value is not None
            )
            or (
                self.provider_kind == "source_field"
                and (
                    self.value is not None
                    or self.source_field_name is None
                    or _TECHNICAL_NAME.fullmatch(self.source_field_name) is None
                )
            )
            or (
                self.provider_kind != "source_field"
                and self.source_field_name is not None
            )
            or self.source_candidates
            != tuple(sorted(set(self.source_candidates), key=lambda item: item[0]))
            or any(
                _TECHNICAL_NAME.fullmatch(name) is None or not label.strip()
                for name, label in self.source_candidates
            )
            or self.selection
            != tuple(sorted(set(self.selection), key=lambda item: item[0]))
            or any(not key.strip() or not label.strip() for key, label in self.selection)
            or self.reference_candidates
            != tuple(
                sorted(
                    set(self.reference_candidates),
                    key=lambda item: item.choice_hash,
                )
            )
            or len({item.choice_hash for item in self.reference_candidates})
            != len(self.reference_candidates)
            or self.incoming_reference_candidates
            != tuple(
                sorted(
                    set(self.incoming_reference_candidates),
                    key=lambda item: item.choice_hash,
                )
            )
            or len(
                {item.choice_hash for item in self.incoming_reference_candidates}
            )
            != len(self.incoming_reference_candidates)
            or (
                self.provider_kind == "incoming_reference"
                and (
                    self.incoming_reference_choice_hash is None
                    or self.incoming_reference_choice_hash
                    not in {
                        item.choice_hash
                        for item in self.incoming_reference_candidates
                    }
                )
            )
            or (
                self.provider_kind != "incoming_reference"
                and self.incoming_reference_choice_hash is not None
            )
        ):
            raise ValueError("Destination create-field evidence is invalid")

    @property
    def key(self) -> tuple[str, str]:
        return self.model, self.field_name


@dataclass(frozen=True, slots=True)
class DestinationCreateFieldEvidence:
    """Encrypted exact defaults bound to one destination matching read."""

    evidence_id: str
    workspace_id: str
    source_selection_hash: str
    source_schema_hash: str
    destination_target_hash: str
    destination_read_principal_hash: str
    destination_read_context_hash: str
    destination_schema_snapshot_hash: str
    values: tuple[DestinationCreateFieldEvidenceValue, ...]
    recorded_at: datetime
    contract_version: int = 1

    def __post_init__(self) -> None:
        try:
            UUID(self.evidence_id)
        except (TypeError, ValueError, AttributeError) as error:
            raise ValueError("Destination create-field evidence ID is invalid") from error
        if not self.workspace_id.strip() or self.recorded_at.tzinfo is None:
            raise ValueError("Destination create-field evidence provenance is invalid")
        hashes = (
            self.source_selection_hash,
            self.source_schema_hash,
            self.destination_target_hash,
            self.destination_read_principal_hash,
            self.destination_read_context_hash,
            self.destination_schema_snapshot_hash,
        )
        if self.contract_version != 1 or any(
            _HASH.fullmatch(value) is None for value in hashes
        ):
            raise ValueError("Destination create-field evidence binding is invalid")
        if self.values != tuple(sorted(self.values, key=lambda item: item.key)):
            raise ValueError("Destination create-field evidence must be ordered")
        if len({item.key for item in self.values}) != len(self.values):
            raise ValueError("Destination create-field evidence must be unique")

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict(include_hash=False))

    def to_dict(self, *, include_hash: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "contract_version": self.contract_version,
            "evidence_id": self.evidence_id,
            "workspace_id": self.workspace_id,
            "source_selection_hash": self.source_selection_hash,
            "source_schema_hash": self.source_schema_hash,
            "destination_target_hash": self.destination_target_hash,
            "destination_read_principal_hash": self.destination_read_principal_hash,
            "destination_read_context_hash": self.destination_read_context_hash,
            "destination_schema_snapshot_hash": self.destination_schema_snapshot_hash,
            "values": [asdict(item) for item in self.values],
            "recorded_at": self.recorded_at.isoformat(),
        }
        if include_hash:
            payload["content_hash"] = self.content_hash
        return payload

    def to_json(self) -> str:
        return canonical_json(self.to_dict())

    @classmethod
    def from_json(cls, value: str) -> DestinationCreateFieldEvidence:
        try:
            payload = json.loads(value)
            result = cls(
                evidence_id=str(payload["evidence_id"]),
                workspace_id=str(payload["workspace_id"]),
                source_selection_hash=str(payload["source_selection_hash"]),
                source_schema_hash=str(payload["source_schema_hash"]),
                destination_target_hash=str(payload["destination_target_hash"]),
                destination_read_principal_hash=str(
                    payload["destination_read_principal_hash"]
                ),
                destination_read_context_hash=str(
                    payload["destination_read_context_hash"]
                ),
                destination_schema_snapshot_hash=str(
                    payload["destination_schema_snapshot_hash"]
                ),
                values=tuple(
                    DestinationCreateFieldEvidenceValue(
                        dataset_id=str(item["dataset_id"]),
                        model=str(item["model"]),
                        field_name=str(item["field_name"]),
                        field_type=str(item["field_type"]),
                        value=item["value"],
                        display_value=str(item["display_value"]),
                        field_contract_hash=str(item["field_contract_hash"]),
                        value_hash=str(item["value_hash"]),
                        field_label=str(item['field_label']),
                        provider_kind=str(item['provider_kind']),
                        source_field_name=(
                            str(item["source_field_name"])
                            if item['source_field_name'] is not None
                            else None
                        ),
                        source_candidates=tuple(
                            (str(choice[0]), str(choice[1]))
                            for choice in item['source_candidates']
                        ),
                        selection=tuple(
                            (str(choice[0]), str(choice[1]))
                            for choice in item['selection']
                        ),
                        reference_candidates=tuple(
                            DestinationCreateReferenceCandidate(
                                choice_hash=str(choice["choice_hash"]),
                                related_model=str(choice["related_model"]),
                                identity_fields=tuple(choice["identity_fields"]),
                                identity=tuple(choice["identity"]),
                                display_value=str(choice["display_value"]),
                                odoo_id=int(choice["odoo_id"]),
                                target_binding_hash=str(choice["target_binding_hash"]),
                            )
                            for choice in item['reference_candidates']
                        ),
                        incoming_reference_candidates=tuple(
                            DestinationCreateIncomingReferenceCandidate(
                                choice_hash=str(choice["choice_hash"]),
                                source_dataset_id=str(
                                    choice["source_dataset_id"]
                                ),
                                source_dataset_name=str(
                                    choice["source_dataset_name"]
                                ),
                                related_model=str(choice["related_model"]),
                                identity_fields=tuple(choice["identity_fields"]),
                                identity=tuple(choice["identity"]),
                                display_value=str(choice["display_value"]),
                                requires_create=bool(choice["requires_create"]),
                                target_binding_hash=str(
                                    choice['target_binding_hash']
                                ),
                            )
                            for choice in item['incoming_reference_candidates']
                        ),
                        incoming_reference_choice_hash=(
                            str(item["incoming_reference_choice_hash"])
                            if item['incoming_reference_choice_hash'] is not None
                            else None
                        ),
                    )
                    for item in payload["values"]
                ),
                recorded_at=datetime.fromisoformat(str(payload["recorded_at"])),
                contract_version=int(payload["contract_version"]),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("Stored destination create-field evidence is invalid") from error
        if payload.get("content_hash") != result.content_hash:
            raise ValueError("Stored destination create-field evidence hash is invalid")
        return result


@dataclass(frozen=True, slots=True)
class DestinationModelMatch:
    """Aggregate matching outcome for one frozen Odoo dataset."""

    dataset_id: str
    dataset_name: str
    model: str
    model_label: str
    source_column_key: str
    key_field: str
    key_field_label: str
    source_row_count: int
    source_distinct_key_count: int
    source_blank_row_count: int
    source_duplicate_key_count: int
    destination_existing_key_count: int
    destination_duplicate_key_count: int
    destination_create_key_count: int
    destination_key_binding_hash: str
    compatible_fields: tuple[str, ...]
    missing_fields: tuple[str, ...]
    incompatible_fields: tuple[str, ...]
    destination_limit_reached: bool
    source_column_keys: tuple[str, ...] = ()
    key_fields: tuple[str, ...] = ()
    destination_managed_fields: tuple[str, ...] = ()
    unresolved_create_fields: tuple[str, ...] = ()
    requires_workflow_handler: bool = False
    excluded_missing_fields: tuple[str, ...] = ()
    excluded_incompatible_fields: tuple[str, ...] = ()
    excluded_source_row_numbers: tuple[int, ...] = ()
    unreferenced_source_row_numbers: tuple[int, ...] = ()
    destination_handling: str = "transfer"
    minimum_create_fields: tuple[str, ...] = ()
    minimum_create_relationship_fields: tuple[str, ...] = ()
    row_inclusion: RowInclusionPolicy = dataclass_field(default_factory=RowInclusionPolicy)
    rule_excluded_source_row_numbers: tuple[int, ...] = ()
    rule_blocked_source_row_numbers: tuple[int, ...] = ()
    scope_fields: tuple[str, ...] = ()
    scope_dataset_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            (len(self.scope_fields) > 1 and not self.hierarchical_identity)
            or len(self.scope_fields) != len(self.scope_dataset_ids)
            or len(set(self.scope_fields)) != len(self.scope_fields)
            or any(_TECHNICAL_NAME.fullmatch(name) is None for name in self.scope_fields)
            or any(not value for value in self.scope_dataset_ids)
            or set(self.scope_fields).intersection(self.key_fields or (self.key_field,))
        ):
            raise ValueError("Destination matching scope is invalid")
        text_values = (
            self.dataset_id,
            self.dataset_name,
            self.model,
            self.model_label,
            self.source_column_key,
            self.key_field,
            self.key_field_label,
        )
        if any(not value.strip() for value in text_values):
            raise ValueError("Destination model matching identity is incomplete")
        if not self.source_column_keys or (
            len(self.source_column_keys) == 1
            and self.source_column_keys[0] != self.source_column_key
        ):
            object.__setattr__(self, "source_column_keys", (self.source_column_key,))
        if not self.key_fields or (
            len(self.key_fields) == 1 and self.key_fields[0] != self.key_field
        ):
            object.__setattr__(self, "key_fields", (self.key_field,))
        if (
            not 1 <= len(self.key_fields) <= 3
            or len(self.source_column_keys) != len(self.key_fields)
            or self.source_column_keys[0] != self.source_column_key
            or self.key_fields[0] != self.key_field
            or len(set(self.source_column_keys)) != len(self.source_column_keys)
            or len(set(self.key_fields)) != len(self.key_fields)
            or any(_TECHNICAL_NAME.fullmatch(field) is None for field in self.key_fields)
        ):
            raise ValueError("Destination composite matching identity is invalid")
        counts = (
            self.source_row_count,
            self.source_distinct_key_count,
            self.source_blank_row_count,
            self.source_duplicate_key_count,
            self.destination_existing_key_count,
            self.destination_duplicate_key_count,
            self.destination_create_key_count,
        )
        if any(value < 0 for value in counts):
            raise ValueError("Destination model matching counts must be nonnegative")
        if (
            self.destination_existing_key_count
            + self.destination_create_key_count
            != self.source_distinct_key_count
        ):
            raise ValueError("Destination model matching totals are inconsistent")
        if _HASH.fullmatch(self.destination_key_binding_hash) is None:
            raise ValueError("Destination key classification binding is invalid")
        if not isinstance(self.requires_workflow_handler, bool):
            raise TypeError("Destination workflow requirement is invalid")
        if self.destination_handling not in DESTINATION_HANDLINGS:
            raise ValueError("Destination handling is invalid")
        if self.destination_handling in DESTINATION_HIERARCHY_UPDATE_HANDLINGS and not self.hierarchical_identity:
            raise ValueError("The hierarchy update policy requires a hierarchy identity")
        if self.hierarchical_identity and (
            self.destination_handling == "transfer"
            or self.row_inclusion.mode is not RowInclusionMode.ALL_ROWS
            or self.excluded_source_row_numbers
            or self.unreferenced_source_row_numbers
            or self.rule_excluded_source_row_numbers
            or self.rule_blocked_source_row_numbers
        ):
            raise ValueError("Hierarchical matching requires all captured rows")
        if any(
            rows != tuple(sorted(set(rows))) or any(type(number) is not int or number < 1 for number in rows)
            for rows in (
                self.excluded_source_row_numbers,
                self.unreferenced_source_row_numbers,
                self.rule_excluded_source_row_numbers,
                self.rule_blocked_source_row_numbers,
            )
        ) or (
            set(self.rule_excluded_source_row_numbers) & set(self.rule_blocked_source_row_numbers)
            or set(self.unreferenced_source_row_numbers) & (
                set(self.excluded_source_row_numbers)
                | set(self.rule_excluded_source_row_numbers)
                | set(self.rule_blocked_source_row_numbers)
            )
        ):
            raise ValueError("Destination excluded source rows are invalid")
        if self.row_inclusion.included_parent_field is not None:
            raise ValueError("Transfer row rules cannot depend on another mapping dataset")
        if self.row_inclusion.mode is RowInclusionMode.ALL_ROWS and (
            self.rule_excluded_source_row_numbers or self.rule_blocked_source_row_numbers
        ):
            raise ValueError("Use every row cannot contain rule exclusions")
        omitted_rows = self.omitted_source_row_numbers
        if (
            any(number < 1 for number in omitted_rows)
            or (
                omitted_rows
                and omitted_rows[-1]
                > self.source_row_count + len(omitted_rows)
            )
        ):
            raise ValueError("Destination excluded source rows are invalid")
        if (
            self.destination_handling != "reference_only"
            and self.unreferenced_source_row_numbers
        ):
            raise ValueError(
                "Only destination references may omit unreferenced source rows"
            )
        field_groups = (
            self.compatible_fields,
            self.missing_fields,
            self.incompatible_fields,
            self.destination_managed_fields,
            self.unresolved_create_fields,
            self.excluded_missing_fields,
            self.excluded_incompatible_fields,
            self.minimum_create_fields,
            self.minimum_create_relationship_fields,
        )
        if any(group != tuple(sorted(set(group))) for group in field_groups):
            raise ValueError("Destination field results must be sorted and unique")
        write_field_groups = (
            self.compatible_fields,
            self.missing_fields,
            self.incompatible_fields,
            self.destination_managed_fields,
            self.excluded_missing_fields,
            self.excluded_incompatible_fields,
        )
        if len(set().union(*map(set, write_field_groups))) != sum(
            len(group) for group in write_field_groups
        ):
            raise ValueError("Destination field results overlap")
        if self.hierarchy_update_only and (
            self.destination_create_key_count
            or self.minimum_create_fields
            or self.minimum_create_relationship_fields
            or self.unresolved_create_fields
            or {*self.key_fields, *self.scope_fields}.intersection(
                (*self.compatible_fields, *self.missing_fields, *self.incompatible_fields)
            )
            or not (self.compatible_fields or self.missing_fields or self.incompatible_fields)
        ):
            raise ValueError("Hierarchy updates require existing identities and non-identity scalar fields")
        if self.hierarchy_update_or_create and (
            not (
                set(self.compatible_fields + self.missing_fields + self.incompatible_fields)
                - {*self.key_fields, *self.scope_fields, *self.minimum_create_relationship_fields}
            )
            or (not self.destination_create_key_count and (
                self.minimum_create_fields
                or self.minimum_create_relationship_fields
                or self.unresolved_create_fields
                or {*self.key_fields, *self.scope_fields}.intersection(
                    (*self.compatible_fields, *self.missing_fields, *self.incompatible_fields)
                )
            ))
        ):
            raise ValueError("Hierarchy upserts require reviewed non-identity scalar fields")
        if not set(self.minimum_create_fields).issubset(
            set(self.compatible_fields)
            | set(self.missing_fields)
            | set(self.incompatible_fields)
        ):
            raise ValueError(
                "Minimum create fields must belong to the compared source fields"
            )
        if not set(self.minimum_create_relationship_fields).issubset(
            set(self.compatible_fields)
            | set(self.missing_fields)
            | set(self.incompatible_fields)
        ):
            raise ValueError(
                "Minimum create relationships must belong to the compared source fields"
            )

    @property
    def hierarchical_identity(self) -> bool:
        """Recognize a reviewed recursive hierarchical identity."""

        return is_hierarchical_identity_scope(
            key_fields=self.key_fields or (self.key_field,), scope_fields=self.scope_fields,
            scope_dataset_ids=self.scope_dataset_ids, dataset_id=self.dataset_id,
        )

    @property
    def excluded_fields(self) -> tuple[str, ...]:
        """Source fields explicitly kept outside this transfer."""

        return tuple(
            sorted(self.excluded_missing_fields + self.excluded_incompatible_fields)
        )

    @property
    def frozen_source_row_count(self) -> int:
        """Total frozen rows before explicit identity exclusions."""

        return self.source_row_count + len(self.omitted_source_row_numbers)

    @property
    def hierarchy_update_only(self) -> bool:
        """An explicitly selected existing-only scalar update of a hierarchy."""

        return self.hierarchical_identity and self.destination_handling == DESTINATION_HIERARCHY_UPDATE_HANDLING

    @property
    def hierarchy_update_or_create(self) -> bool:
        """An ordinary hierarchy may update scalars and create missing identities."""

        return self.hierarchical_identity and self.destination_handling == DESTINATION_HIERARCHY_UPSERT_HANDLING

    @property
    def hierarchy_updates(self) -> bool:
        """Both explicit hierarchies that permit updates preserve existing identity."""

        return self.hierarchy_update_only or self.hierarchy_update_or_create

    @property
    def omitted_source_row_numbers(self) -> tuple[int, ...]:
        """Rows outside execution through a decision or reference-only scope."""

        return tuple(
            sorted(
                set(self.excluded_source_row_numbers)
                | set(self.unreferenced_source_row_numbers)
                | set(self.rule_excluded_source_row_numbers)
                | set(self.rule_blocked_source_row_numbers)
            )
        )

    @property
    def blocking_reasons(self) -> tuple[str, ...]:
        """Return deterministic reasons this model cannot advance."""

        reasons: list[str] = []
        if self.rule_blocked_source_row_numbers:
            reasons.append("ROW_INCLUSION_CANNOT_EVALUATE")
        if self.row_inclusion.mode is RowInclusionMode.MATCHING_ROWS and self.source_row_count == 0:
            reasons.append("ROW_INCLUSION_ZERO_INCLUDED")
        if self.source_blank_row_count:
            reasons.append("SOURCE_KEY_BLANK")
        if self.source_duplicate_key_count:
            reasons.append("SOURCE_KEY_DUPLICATE")
        if self.destination_duplicate_key_count:
            reasons.append("DESTINATION_KEY_DUPLICATE")
        if self.destination_limit_reached:
            reasons.append("DESTINATION_MATCH_LIMIT_REACHED")
        if (
            self.destination_create_key_count
            and (
                self.destination_handling in DESTINATION_NO_WRITE_HANDLINGS
                or (self.hierarchical_identity and (
                    not set(self.key_fields).issubset(self.minimum_create_fields)
                    or not set(self.scope_fields).issubset(self.minimum_create_relationship_fields)
                ))
            )
        ):
            reasons.append("DESTINATION_REUSE_RECORD_MISSING")
        return tuple(reasons)

    @property
    def write_blocking_reasons(self) -> tuple[str, ...]:
        """Field issues that matter only when this model will receive writes."""

        if self.destination_handling in DESTINATION_NO_WRITE_HANDLINGS:
            return ()
        minimum_only = self.destination_handling in DESTINATION_CREATE_ONLY_HANDLINGS
        if minimum_only and not self.destination_create_key_count:
            return ()
        relevant_fields = set(self.minimum_create_fields) | set(
            self.minimum_create_relationship_fields
        )
        reasons = []
        if self.missing_fields and (
            not minimum_only or relevant_fields.intersection(self.missing_fields)
        ):
            reasons.append("DESTINATION_FIELDS_MISSING")
        if self.incompatible_fields and (
            not minimum_only
            or relevant_fields.intersection(self.incompatible_fields)
        ):
            reasons.append("DESTINATION_FIELDS_INCOMPATIBLE")
        if self.destination_create_key_count and self.unresolved_create_fields:
            reasons.append("DESTINATION_CREATE_FIELDS_UNRESOLVED")
        if self.requires_workflow_handler:
            reasons.append("DESTINATION_WORKFLOW_HANDLER_REQUIRED")
        return tuple(reasons)

    @property
    def ready(self) -> bool:
        return not self.blocking_reasons


@dataclass(frozen=True, slots=True)
class DestinationRelationshipMatch:
    """Portable resolution evidence for one captured Odoo relationship.

    Numeric Odoo identifiers and business-key values stay outside this plan.
    The plan retains only technical identities, aggregate resolution counts,
    and the operation that a later ordered transfer must perform.
    """

    dataset_id: str
    dataset_name: str
    model: str
    model_label: str
    field_name: str
    field_label: str
    kind: str
    related_dataset_id: str
    related_dataset_name: str
    related_model: str
    related_model_label: str
    related_key_field: str
    operation: str
    inverse_field: str | None
    source_owner_count: int
    source_link_count: int
    source_blank_owner_count: int
    destination_reused_link_count: int
    incoming_link_count: int
    missing_related_record_count: int
    ambiguous_destination_link_count: int
    source_evidence_available: bool
    required: bool
    related_key_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        text_values = (
            self.dataset_id,
            self.dataset_name,
            self.model,
            self.model_label,
            self.field_name,
            self.field_label,
            self.related_dataset_id,
            self.related_dataset_name,
            self.related_model,
            self.related_model_label,
            self.related_key_field,
        )
        if any(not value.strip() for value in text_values):
            raise ValueError("Destination relationship identity is incomplete")
        if not self.related_key_fields:
            object.__setattr__(self, "related_key_fields", (self.related_key_field,))
        if (
            self.related_key_fields[0] != self.related_key_field
            or len(set(self.related_key_fields)) != len(self.related_key_fields)
            or any(_TECHNICAL_NAME.fullmatch(field) is None for field in self.related_key_fields)
        ):
            raise ValueError("Destination relationship composite identity is invalid")
        for value in (
            self.model,
            self.field_name,
            self.related_model,
            self.related_key_field,
        ):
            if _TECHNICAL_NAME.fullmatch(value) is None:
                raise ValueError("Destination relationship identity is invalid")
        if self.kind not in {"many2one", "many2many"}:
            raise ValueError("Destination relationship kind is unsupported")
        expected_operation = "set" if self.kind == "many2one" else "replace"
        if self.operation != expected_operation:
            raise ValueError("Destination relationship operation is invalid")
        if self.inverse_field is not None and (
            _TECHNICAL_NAME.fullmatch(self.inverse_field) is None
        ):
            raise ValueError("Destination relationship inverse is invalid")
        counts = (
            self.source_owner_count,
            self.source_link_count,
            self.source_blank_owner_count,
            self.destination_reused_link_count,
            self.incoming_link_count,
            self.missing_related_record_count,
            self.ambiguous_destination_link_count,
        )
        if any(value < 0 for value in counts):
            raise ValueError("Destination relationship counts must be nonnegative")
        if self.source_blank_owner_count > self.source_owner_count:
            raise ValueError("Destination relationship owner totals are inconsistent")
        resolved_links = (
            self.destination_reused_link_count
            + self.incoming_link_count
            + self.missing_related_record_count
            + self.ambiguous_destination_link_count
        )
        if self.source_evidence_available and resolved_links != self.source_link_count:
            raise ValueError("Destination relationship link totals are inconsistent")
        if not self.source_evidence_available and any(
            (
                self.source_owner_count,
                self.source_link_count,
                self.source_blank_owner_count,
                self.destination_reused_link_count,
                self.incoming_link_count,
                self.missing_related_record_count,
                self.ambiguous_destination_link_count,
            )
        ):
            raise ValueError("Unavailable relationship evidence must not contain counts")

    @property
    def blocking_reasons(self) -> tuple[str, ...]:
        reasons: list[str] = []
        if not self.source_evidence_available:
            reasons.append("SOURCE_RELATION_EVIDENCE_MISSING")
        if self.required and self.source_blank_owner_count:
            reasons.append("SOURCE_REQUIRED_RELATION_BLANK")
        if self.missing_related_record_count:
            reasons.append("SOURCE_RELATED_RECORD_MISSING")
        if self.ambiguous_destination_link_count:
            reasons.append("DESTINATION_RELATED_KEY_DUPLICATE")
        return tuple(reasons)

    @property
    def ready(self) -> bool:
        return not self.blocking_reasons


@dataclass(frozen=True, slots=True)
class DestinationMatchPlan:
    """Current Stage 5 decision bound to source, destination, and access."""

    workspace_id: str
    source_selection_hash: str
    source_schema_hash: str
    destination_target_hash: str
    destination_credential_binding_hash: str
    destination_read_principal_hash: str
    destination_read_permission_hash: str
    destination_read_context_hash: str
    destination_schema_snapshot_hash: str
    destination_record_snapshot_hash: str
    model_matches: tuple[DestinationModelMatch, ...]
    recorded_at: datetime
    recorded_by: str
    relationship_matches: tuple[DestinationRelationshipMatch, ...] = ()
    create_field_decisions: tuple[DestinationCreateFieldDecision, ...] = ()
    create_field_evidence_id: str | None = None
    create_field_evidence_hash: str | None = None
    protected_create_field_artifact_hash: str | None = None
    contract_version: int = DESTINATION_MATCH_CONTRACT_VERSION
    row_inclusion_confirmation_hash: str | None = None
    create_field_evidence: DestinationCreateFieldEvidence | None = dataclass_field(
        default=None,
        compare=False,
        repr=False,
    )
    identity_alias_bindings: tuple[DestinationIdentityAliasBinding, ...] = ()
    identity_alias_evidence_id: str | None = None
    identity_alias_evidence_hash: str | None = None
    protected_identity_alias_artifact_hash: str | None = None
    identity_alias_evidence: DestinationIdentityAliasEvidence | None = dataclass_field(
        default=None, compare=False, repr=False,
    )

    def __post_init__(self) -> None:
        _require_current_match_format(self.contract_version)
        alias_references = (
            self.identity_alias_evidence_id, self.identity_alias_evidence_hash,
            self.protected_identity_alias_artifact_hash,
        )
        if self.identity_alias_bindings:
            if self.identity_alias_bindings != tuple(sorted(self.identity_alias_bindings, key=lambda item: item.key)):
                raise ValueError("Destination identity alias bindings must be ordered")
            if len({item.dataset_id for item in self.identity_alias_bindings}) != len(self.identity_alias_bindings):
                raise ValueError("Destination identity alias bindings must be unique")
            if alias_references[0] is None or alias_references[1] is None:
                raise ValueError("Destination identity alias evidence reference is missing")
            try:
                UUID(alias_references[0])
            except (TypeError, ValueError, AttributeError) as error:
                raise ValueError("Destination identity alias evidence reference is invalid") from error
            if _HASH.fullmatch(alias_references[1]) is None or (
                alias_references[2] is not None and _HASH.fullmatch(alias_references[2]) is None
            ):
                raise ValueError("Destination identity alias evidence hash is invalid")
            matched = {item.dataset_id: item for item in self.model_matches}
            for alias in self.identity_alias_bindings:
                model = matched.get(alias.dataset_id)
                if model is None or (
                    model.model != alias.model or model.key_fields != alias.binding.key_fields
                    or model.destination_handling != alias.binding.destination_handling
                    or model.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS
                    or model.scope_fields
                ):
                    raise ValueError("Destination identity aliases require an unscoped existing-record-only dataset")
        elif any(value is not None for value in alias_references) or self.identity_alias_evidence is not None:
            raise ValueError("Destination identity alias evidence requires reviewed bindings")
        if self.identity_alias_evidence is not None:
            validate_destination_identity_alias_evidence(self, self.identity_alias_evidence)
        if self.row_inclusion_confirmation_hash is not None and (
            self.row_inclusion_confirmation_hash != self.row_inclusion_scope_hash
            or not self.row_inclusion_confirmable
        ):
            raise ValueError("Destination row confirmation does not match checked rows")
        if not self.workspace_id.strip() or not self.recorded_by.strip():
            raise ValueError("Destination matching provenance is incomplete")
        hashes = (
            self.source_selection_hash,
            self.source_schema_hash,
            self.destination_target_hash,
            self.destination_credential_binding_hash,
            self.destination_read_principal_hash,
            self.destination_read_permission_hash,
            self.destination_read_context_hash,
            self.destination_schema_snapshot_hash,
            self.destination_record_snapshot_hash,
        )
        if any(_HASH.fullmatch(value) is None for value in hashes):
            raise ValueError("Destination matching contains an invalid evidence hash")
        if self.recorded_at.tzinfo is None:
            raise ValueError("Destination matching time must be timezone-aware")
        if self.model_matches != tuple(
            sorted(self.model_matches, key=lambda item: item.model)
        ):
            raise ValueError("Destination model matches must be model ordered")
        if len({item.model for item in self.model_matches}) != len(
            self.model_matches
        ) or len({item.dataset_id for item in self.model_matches}) != len(
            self.model_matches
        ):
            raise ValueError("Destination model matches must be unique")
        models_by_id = {item.dataset_id: item for item in self.model_matches}
        for item in self.model_matches:
            if item.hierarchical_identity:
                for scope_id in item.scope_dataset_ids[1:]:
                    scope = models_by_id.get(scope_id)
                    if (
                        scope is None or scope.scope_fields
                        or scope.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS
                    ):
                        raise ValueError("Hierarchical matching requires any additional scope to use a selected existing-only identity")
            elif any(
                parent_id not in models_by_id or parent_id == item.dataset_id
                or models_by_id[parent_id].scope_fields
                for parent_id in item.scope_dataset_ids
            ):
                raise ValueError("Destination matching scope requires a selected unscoped parent")
        if self.relationship_matches != tuple(
            sorted(
                self.relationship_matches,
                key=lambda item: (item.model, item.field_name),
            )
        ):
            raise ValueError("Destination relationship matches must be ordered")
        if len(
            {(item.model, item.field_name) for item in self.relationship_matches}
        ) != len(self.relationship_matches):
            raise ValueError("Destination relationship matches must be unique")
        if self.create_field_decisions != tuple(
            sorted(self.create_field_decisions, key=lambda item: item.key)
        ):
            raise ValueError("Destination create-field decisions must be ordered")
        if len({item.key for item in self.create_field_decisions}) != len(
            self.create_field_decisions
        ):
            raise ValueError("Destination create-field decisions must be unique")
        reuse_dataset_ids = {
            item.dataset_id
            for item in self.model_matches
            if item.destination_handling in DESTINATION_NO_WRITE_HANDLINGS
        }
        if any(
            item.dataset_id in reuse_dataset_ids
            for item in self.create_field_decisions
        ) or any(
            item.related_dataset_id in reuse_dataset_ids
            and item.incoming_link_count
            for item in self.relationship_matches
        ):
            raise ValueError("Reuse-only destination records cannot contain incoming writes")
        references = (
            self.create_field_evidence_id,
            self.create_field_evidence_hash,
            self.protected_create_field_artifact_hash,
        )
        if any(value is not None for value in references):
            if references[0] is None or references[1] is None:
                raise ValueError("Destination create-field evidence reference is missing")
            try:
                UUID(references[0])
            except (TypeError, ValueError, AttributeError) as error:
                raise ValueError(
                    "Destination create-field evidence reference is invalid"
                ) from error
            if _HASH.fullmatch(references[1]) is None or (
                references[2] is not None and _HASH.fullmatch(references[2]) is None
            ):
                raise ValueError("Destination create-field evidence hash is invalid")
        elif self.create_field_decisions or self.create_field_evidence is not None:
            raise ValueError("Destination create-field evidence reference is missing")
        if self.create_field_evidence is not None:
            evidence = self.create_field_evidence
            if (
                evidence.evidence_id != self.create_field_evidence_id
                or evidence.content_hash != self.create_field_evidence_hash
                or evidence.workspace_id != self.workspace_id
                or evidence.source_selection_hash != self.source_selection_hash
                or evidence.source_schema_hash != self.source_schema_hash
                or evidence.destination_target_hash != self.destination_target_hash
                or evidence.destination_read_principal_hash
                != self.destination_read_principal_hash
                or evidence.destination_read_context_hash
                != self.destination_read_context_hash
                or evidence.destination_schema_snapshot_hash
                != self.destination_schema_snapshot_hash
                or not {item.key for item in self.create_field_decisions}.issubset(
                    {item.key for item in evidence.values}
                )
                or (
                    any(
                        item.dataset_id in reuse_dataset_ids
                        for item in evidence.values
                    )
                )
            ):
                raise ValueError("Destination create-field evidence does not match the plan")

    @property
    def ready(self) -> bool:
        return (
            bool(self.model_matches)
            and all(item.ready for item in self.model_matches)
            and all(item.ready for item in self.relationship_matches)
            and self.row_inclusion_confirmed
        )

    @property
    def row_inclusion_scope_hash(self) -> str:
        """Bind confirmation to rule meaning and every original row decision."""

        return content_hash({
            "source_selection_hash": self.source_selection_hash,
            "source_schema_hash": self.source_schema_hash,
            "datasets": [
                {
                    "dataset_id": item.dataset_id,
                    "row_inclusion": _transfer_row_inclusion_payload(item.row_inclusion),
                    "source_rows": item.frozen_source_row_count,
                    "included_rows": item.source_row_count,
                    "rule_excluded": item.rule_excluded_source_row_numbers,
                    "cannot_evaluate": item.rule_blocked_source_row_numbers,
                    "put_aside": item.excluded_source_row_numbers,
                    "unreferenced": item.unreferenced_source_row_numbers,
                }
                for item in self.model_matches
            ],
        })

    @property
    def row_inclusion_confirmable(self) -> bool:
        """Reject unknown typed values and rules that include no source rows."""

        return not any(
            code in {"ROW_INCLUSION_CANNOT_EVALUATE", "ROW_INCLUSION_ZERO_INCLUDED"}
            for item in self.model_matches for code in item.blocking_reasons
        )

    @property
    def row_inclusion_confirmed(self) -> bool:
        """Require explicit confirmation whenever a rule excludes source rows."""

        return not any(item.rule_excluded_source_row_numbers for item in self.model_matches) or (
            self.row_inclusion_confirmation_hash == self.row_inclusion_scope_hash
        )

    @property
    def pending_create_field_decisions(
        self,
    ) -> tuple[DestinationCreateFieldDecision, ...]:
        return tuple(
            item
            for item in self.create_field_decisions
            if item.decision_kind == "review" and not item.reviewed
        )

    @property
    def create_field_defaults_complete(self) -> bool:
        return not self.pending_create_field_decisions and not any(
            item.destination_create_key_count and item.unresolved_create_fields
            for item in self.model_matches
        )

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict(include_hash=False))

    def to_dict(self, *, include_hash: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "contract_version": self.contract_version,
            "workspace_id": self.workspace_id,
            "source_selection_hash": self.source_selection_hash,
            "source_schema_hash": self.source_schema_hash,
            "destination_target_hash": self.destination_target_hash,
            "destination_credential_binding_hash": self.destination_credential_binding_hash,
            "destination_read_principal_hash": self.destination_read_principal_hash,
            "destination_read_permission_hash": self.destination_read_permission_hash,
            "destination_read_context_hash": self.destination_read_context_hash,
            "destination_schema_snapshot_hash": self.destination_schema_snapshot_hash,
            "destination_record_snapshot_hash": self.destination_record_snapshot_hash,
            "model_matches": [
                {
                    name: _transfer_row_inclusion_payload(item.row_inclusion)
                    if name == "row_inclusion" else value
                    for name, value in asdict(item).items()
                }
                for item in self.model_matches
            ],
            "recorded_at": self.recorded_at.isoformat(),
            "recorded_by": self.recorded_by,
            "relationship_matches": [asdict(item) for item in self.relationship_matches],
            "create_field_decisions": [asdict(item) for item in self.create_field_decisions],
            "create_field_evidence_id": self.create_field_evidence_id,
            "create_field_evidence_hash": self.create_field_evidence_hash,
            "protected_create_field_artifact_hash": self.protected_create_field_artifact_hash,
            "row_inclusion_confirmation_hash": self.row_inclusion_confirmation_hash,
            "identity_alias_bindings": [item.to_dict() for item in self.identity_alias_bindings],
            "identity_alias_evidence_id": self.identity_alias_evidence_id,
            "identity_alias_evidence_hash": self.identity_alias_evidence_hash,
            "protected_identity_alias_artifact_hash": self.protected_identity_alias_artifact_hash,
        }
        if include_hash:
            payload["content_hash"] = self.content_hash
        return payload

    def to_json(self) -> str:
        return canonical_json(self.to_dict())

    @classmethod
    def from_json(cls, value: str) -> DestinationMatchPlan:
        try:
            payload = json.loads(value)
            contract_version = payload["contract_version"]
            _require_current_match_format(contract_version)
            result = cls(
                workspace_id=str(payload["workspace_id"]),
                source_selection_hash=str(payload["source_selection_hash"]),
                source_schema_hash=str(payload["source_schema_hash"]),
                destination_target_hash=str(payload["destination_target_hash"]),
                destination_credential_binding_hash=str(
                    payload["destination_credential_binding_hash"]
                ),
                destination_read_principal_hash=str(
                    payload["destination_read_principal_hash"]
                ),
                destination_read_permission_hash=str(
                    payload["destination_read_permission_hash"]
                ),
                destination_read_context_hash=str(
                    payload["destination_read_context_hash"]
                ),
                destination_schema_snapshot_hash=str(
                    payload["destination_schema_snapshot_hash"]
                ),
                destination_record_snapshot_hash=str(
                    payload["destination_record_snapshot_hash"]
                ),
                model_matches=tuple(
                    DestinationModelMatch(
                        dataset_id=str(item["dataset_id"]),
                        dataset_name=str(item["dataset_name"]),
                        model=str(item["model"]),
                        model_label=str(item["model_label"]),
                        source_column_key=str(item["source_column_key"]),
                        key_field=str(item["key_field"]),
                        key_field_label=str(item["key_field_label"]),
                        source_row_count=int(item["source_row_count"]),
                        source_distinct_key_count=int(
                            item["source_distinct_key_count"]
                        ),
                        source_blank_row_count=int(item["source_blank_row_count"]),
                        source_duplicate_key_count=int(
                            item["source_duplicate_key_count"]
                        ),
                        destination_existing_key_count=int(
                            item["destination_existing_key_count"]
                        ),
                        destination_duplicate_key_count=int(
                            item["destination_duplicate_key_count"]
                        ),
                        destination_create_key_count=int(
                            item["destination_create_key_count"]
                        ),
                        destination_key_binding_hash=str(
                            item['destination_key_binding_hash']
                        ),
                        compatible_fields=tuple(item["compatible_fields"]),
                        missing_fields=tuple(item["missing_fields"]),
                        incompatible_fields=tuple(item["incompatible_fields"]),
                        destination_limit_reached=bool(
                            item["destination_limit_reached"]
                        ),
                        source_column_keys=tuple(item['source_column_keys']),
                        key_fields=tuple(item['key_fields']),
                        scope_fields=tuple(item['scope_fields']),
                        scope_dataset_ids=tuple(item['scope_dataset_ids']),
                        destination_managed_fields=tuple(
                            item['destination_managed_fields']
                        ),
                        unresolved_create_fields=tuple(
                            item['unresolved_create_fields']
                        ),
                        requires_workflow_handler=bool(
                            item['requires_workflow_handler']
                        ),
                        excluded_missing_fields=tuple(
                            item['excluded_missing_fields']
                        ),
                        excluded_incompatible_fields=tuple(
                            item['excluded_incompatible_fields']
                        ),
                        excluded_source_row_numbers=tuple(
                            int(number)
                            for number in item['excluded_source_row_numbers']
                        ),
                        unreferenced_source_row_numbers=tuple(
                            int(number)
                            for number in item['unreferenced_source_row_numbers']
                        ),
                        destination_handling=str(
                            item['destination_handling']
                        ),
                        minimum_create_fields=tuple(
                            item['minimum_create_fields']
                        ),
                        minimum_create_relationship_fields=tuple(
                            item['minimum_create_relationship_fields']
                        ),
                        row_inclusion=row_inclusion_policy_from_dict(
                            item['row_inclusion']
                        ),
                        rule_excluded_source_row_numbers=tuple(
                            item['rule_excluded_source_row_numbers']
                        ),
                        rule_blocked_source_row_numbers=tuple(
                            item['rule_blocked_source_row_numbers']
                        ),
                    )
                    for item in payload["model_matches"]
                ),
                recorded_at=datetime.fromisoformat(str(payload["recorded_at"])),
                recorded_by=str(payload["recorded_by"]),
                relationship_matches=tuple(
                    DestinationRelationshipMatch(
                        dataset_id=str(item["dataset_id"]),
                        dataset_name=str(item["dataset_name"]),
                        model=str(item["model"]),
                        model_label=str(item["model_label"]),
                        field_name=str(item["field_name"]),
                        field_label=str(item["field_label"]),
                        kind=str(item["kind"]),
                        related_dataset_id=str(item["related_dataset_id"]),
                        related_dataset_name=str(item["related_dataset_name"]),
                        related_model=str(item["related_model"]),
                        related_model_label=str(item["related_model_label"]),
                        related_key_field=str(item["related_key_field"]),
                        operation=str(item["operation"]),
                        inverse_field=(
                            str(item["inverse_field"])
                            if item['inverse_field'] is not None
                            else None
                        ),
                        source_owner_count=int(item["source_owner_count"]),
                        source_link_count=int(item["source_link_count"]),
                        source_blank_owner_count=int(
                            item["source_blank_owner_count"]
                        ),
                        destination_reused_link_count=int(
                            item["destination_reused_link_count"]
                        ),
                        incoming_link_count=int(item["incoming_link_count"]),
                        missing_related_record_count=int(
                            item["missing_related_record_count"]
                        ),
                        ambiguous_destination_link_count=int(
                            item["ambiguous_destination_link_count"]
                        ),
                        source_evidence_available=bool(
                            item["source_evidence_available"]
                        ),
                        required=bool(item["required"]),
                        related_key_fields=tuple(item['related_key_fields']),
                    )
                    for item in payload['relationship_matches']
                ),
                create_field_decisions=tuple(
                    DestinationCreateFieldDecision(
                        dataset_id=str(item["dataset_id"]),
                        model=str(item["model"]),
                        model_label=str(item["model_label"]),
                        field_name=str(item["field_name"]),
                        field_label=str(item["field_label"]),
                        field_type=str(item["field_type"]),
                        provider_kind=str(item["provider_kind"]),
                        decision_kind=str(item["decision_kind"]),
                        reason=str(item["reason"]),
                        field_contract_hash=str(item["field_contract_hash"]),
                        value_hash=str(item["value_hash"]),
                        reviewed=bool(item["reviewed"]),
                        source_field_name=(
                            str(item["source_field_name"])
                            if item['source_field_name'] is not None
                            else None
                        ),
                        related_model=(
                            str(item["related_model"])
                            if item['related_model'] is not None
                            else None
                        ),
                        related_identity_fields=tuple(
                            item['related_identity_fields']
                        ),
                        source_dataset_id=(
                            str(item["source_dataset_id"])
                            if item['source_dataset_id'] is not None
                            else None
                        ),
                        source_reference_requires_create=(
                            bool(item["source_reference_requires_create"])
                            if item['source_reference_requires_create']
                            is not None
                            else None
                        ),
                    )
                    for item in payload['create_field_decisions']
                ),
                create_field_evidence_id=(
                    str(payload["create_field_evidence_id"])
                    if payload['create_field_evidence_id'] is not None
                    else None
                ),
                create_field_evidence_hash=(
                    str(payload["create_field_evidence_hash"])
                    if payload['create_field_evidence_hash'] is not None
                    else None
                ),
                protected_create_field_artifact_hash=(
                    str(payload["protected_create_field_artifact_hash"])
                    if payload['protected_create_field_artifact_hash'] is not None
                    else None
                ),
                contract_version=contract_version,
                row_inclusion_confirmation_hash=payload['row_inclusion_confirmation_hash'],
                identity_alias_bindings=tuple(
                    DestinationIdentityAliasBinding.from_dict(item)
                    for item in payload['identity_alias_bindings']
                ),
                identity_alias_evidence_id=payload['identity_alias_evidence_id'],
                identity_alias_evidence_hash=payload['identity_alias_evidence_hash'],
                protected_identity_alias_artifact_hash=payload['protected_identity_alias_artifact_hash'],
            )
        except RetiredDestinationMatchPlanError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("Stored destination matching plan is invalid") from error
        if payload.get("content_hash") != result.content_hash:
            raise ValueError("Stored destination matching plan hash is invalid")
        return result


def validate_destination_identity_alias_evidence(
    plan: DestinationMatchPlan, evidence: DestinationIdentityAliasEvidence,
) -> None:
    """Reject decrypted aliases from any other source, target, access or read."""

    if (
        evidence.evidence_id != plan.identity_alias_evidence_id
        or evidence.content_hash != plan.identity_alias_evidence_hash
        or evidence.public_bindings != plan.identity_alias_bindings
        or any(
            getattr(evidence, name) != getattr(plan, name)
            for name in (
                "workspace_id", "source_selection_hash", "source_schema_hash",
                "destination_target_hash", "destination_credential_binding_hash",
                "destination_read_principal_hash", "destination_read_permission_hash",
                "destination_read_context_hash", "destination_schema_snapshot_hash",
                "destination_record_snapshot_hash",
            )
        )
    ):
        raise ValueError("Protected destination identity aliases do not match the plan")


def _transfer_row_inclusion_payload(policy: RowInclusionPolicy) -> dict[str, Any]:
    payload = asdict(policy)
    payload.pop("included_parent_field")
    return payload


def confirm_destination_row_inclusion(
    plan: DestinationMatchPlan,
    *,
    expected_plan_hash: str,
) -> DestinationMatchPlan:
    """Confirm the exact checked transfer population before later approval."""

    if plan.content_hash != expected_plan_hash:
        raise ValueError("The checked rows changed. Review them again before confirming.")
    if plan.contract_version != DESTINATION_MATCH_CONTRACT_VERSION or not plan.row_inclusion_confirmable:
        raise ValueError("Correct the rows-to-use rule and check again before confirming.")
    return replace(plan, row_inclusion_confirmation_hash=plan.row_inclusion_scope_hash)


def set_destination_field_exclusion(
    plan: DestinationMatchPlan,
    *,
    model: str,
    field_name: str,
    excluded: bool,
) -> DestinationMatchPlan:
    """Explicitly keep one unresolved source field outside or inside writes."""

    if plan.contract_version != DESTINATION_MATCH_CONTRACT_VERSION:
        raise ValueError("Check destination matching again before changing field scope")
    if (
        _TECHNICAL_NAME.fullmatch(model) is None
        or _TECHNICAL_NAME.fullmatch(field_name) is None
    ):
        raise ValueError("Choose a current destination field issue")
    matches = {item.model: item for item in plan.model_matches}
    current = matches.get(model)
    if current is None:
        raise ValueError("The destination record type is no longer current")
    if field_name in (*current.key_fields, *current.scope_fields):
        raise ValueError("A matching field cannot be put aside")
    if any(
        relation.model == model and relation.field_name == field_name
        for relation in plan.relationship_matches
    ):
        raise ValueError(
            "A related-record field cannot be put aside after relationship review"
        )

    missing = set(current.missing_fields)
    incompatible = set(current.incompatible_fields)
    excluded_missing = set(current.excluded_missing_fields)
    excluded_incompatible = set(current.excluded_incompatible_fields)
    if excluded:
        if field_name in missing:
            missing.remove(field_name)
            excluded_missing.add(field_name)
        elif field_name in incompatible:
            incompatible.remove(field_name)
            excluded_incompatible.add(field_name)
        elif field_name not in excluded_missing | excluded_incompatible:
            raise ValueError("Choose a current missing or incompatible field")
    else:
        if field_name in excluded_missing:
            excluded_missing.remove(field_name)
            missing.add(field_name)
        elif field_name in excluded_incompatible:
            excluded_incompatible.remove(field_name)
            incompatible.add(field_name)
        else:
            raise ValueError("Choose a field that is currently put aside")

    matches[model] = replace(
        current,
        missing_fields=tuple(sorted(missing)),
        incompatible_fields=tuple(sorted(incompatible)),
        excluded_missing_fields=tuple(sorted(excluded_missing)),
        excluded_incompatible_fields=tuple(sorted(excluded_incompatible)),
    )
    return replace(
        plan,
        model_matches=tuple(sorted(matches.values(), key=lambda item: item.model)),
    )


def confirm_destination_create_field_defaults(
    plan: DestinationMatchPlan,
    evidence: DestinationCreateFieldEvidence,
    selected_keys: set[tuple[str, str]],
) -> DestinationMatchPlan:
    """Confirm every pending exact default without copying its value into the plan."""

    if plan.create_field_evidence is not None:
        raise ValueError("Confirm stored destination create-field evidence")
    if (
        plan.create_field_evidence_id != evidence.evidence_id
        or plan.create_field_evidence_hash != evidence.content_hash
        or evidence.workspace_id != plan.workspace_id
        or evidence.source_selection_hash != plan.source_selection_hash
        or evidence.source_schema_hash != plan.source_schema_hash
        or evidence.destination_target_hash != plan.destination_target_hash
        or evidence.destination_read_principal_hash
        != plan.destination_read_principal_hash
        or evidence.destination_read_context_hash != plan.destination_read_context_hash
        or evidence.destination_schema_snapshot_hash
        != plan.destination_schema_snapshot_hash
    ):
        raise ValueError("Destination create-field evidence no longer matches")
    pending = {item.key for item in plan.pending_create_field_decisions}
    if not pending or selected_keys != pending:
        raise ValueError("Confirm every current Odoo default shown for review")
    evidence_by_key = {item.key: item for item in evidence.values}
    for decision in plan.create_field_decisions:
        protected = evidence_by_key.get(decision.key)
        if protected is None or (
            protected.field_contract_hash != decision.field_contract_hash
            or protected.value_hash != decision.value_hash
        ):
            raise ValueError("Destination create-field evidence changed")
    decisions = tuple(
        replace(item, reviewed=True) if item.key in pending else item
        for item in plan.create_field_decisions
    )
    resolved_by_model: dict[str, set[str]] = {}
    for item in decisions:
        if item.reviewed:
            resolved_by_model.setdefault(item.model, set()).add(item.field_name)
    models = tuple(
        replace(
            item,
            unresolved_create_fields=tuple(
                field_name
                for field_name in item.unresolved_create_fields
                if field_name not in resolved_by_model.get(item.model, set())
            ),
        )
        for item in plan.model_matches
    )
    return replace(
        plan,
        model_matches=models,
        create_field_decisions=decisions,
    )


def choose_destination_create_field_provider(
    plan: DestinationMatchPlan,
    evidence: DestinationCreateFieldEvidence,
    *,
    model: str,
    field_name: str,
    provider_kind: str,
    fixed_value: _FixedCreateValue = None,
    source_field_name: str | None = None,
    reference_choice_hash: str | None = None,
    incoming_reference_choice_hash: str | None = None,
) -> DestinationMatchPlan:
    """Choose one reviewed create-only provider and rotate protected evidence."""

    _require_create_field_evidence(plan, evidence)
    key = (model, field_name)
    current = next((item for item in evidence.values if item.key == key), None)
    match = next((item for item in plan.model_matches if item.model == model), None)
    if (
        current is None
        or match is None
        or not match.destination_create_key_count
        or field_name not in match.unresolved_create_fields
    ):
        raise ValueError("Choose a current required field for new records")
    candidate: DestinationCreateReferenceCandidate | None = None
    incoming_candidate: DestinationCreateIncomingReferenceCandidate | None = None
    selected_reference_choice_hash: str | None = None
    selected_incoming_reference_choice_hash: str | None = None
    related_model: str | None = None
    related_identity_fields: tuple[str, ...] = ()
    source_dataset_id: str | None = None
    source_reference_requires_create: bool | None = None
    if provider_kind == "fixed_value":
        if not _valid_fixed_create_value(current, fixed_value):
            raise ValueError("Enter a valid value for the current destination field")
        source_field_name = None
        protected_value = fixed_value
        display_value = _fixed_display_value(current, fixed_value)
        reason = "Use this reviewed value only when Impodo creates a new record."
    elif provider_kind == "source_field":
        candidate_names = {name for name, _label in current.source_candidates}
        if source_field_name not in candidate_names:
            raise ValueError("Choose a compatible captured source field")
        protected_value = None
        display_value = next(
            label for name, label in current.source_candidates if name == source_field_name
        )
        reason = "Copy this captured source field only when Impodo creates a new record."
    elif provider_kind == "existing_reference":
        candidate = next(
            (
                item for item in current.reference_candidates
                if item.choice_hash == reference_choice_hash
            ),
            None,
        )
        if current.field_type != "many2one" or candidate is None:
            raise ValueError("Choose a current destination record by its business key")
        source_field_name = None
        protected_value = candidate.odoo_id
        display_value = candidate.display_value
        selected_reference_choice_hash = candidate.choice_hash
        related_model = candidate.related_model
        related_identity_fields = candidate.identity_fields
        reason = (
            "Use this reviewed destination record only when Impodo creates a new record."
        )
    elif provider_kind == "incoming_reference":
        incoming_candidate = next(
            (
                item for item in current.incoming_reference_candidates
                if item.choice_hash == incoming_reference_choice_hash
            ),
            None,
        )
        if current.field_type != "many2one" or incoming_candidate is None:
            raise ValueError("Choose one current source record by its business key")
        source_field_name = None
        protected_value = None
        display_value = (
            f"{incoming_candidate.source_dataset_name}: "
            f"{incoming_candidate.display_value}"
        )
        selected_incoming_reference_choice_hash = incoming_candidate.choice_hash
        related_model = incoming_candidate.related_model
        related_identity_fields = incoming_candidate.identity_fields
        source_dataset_id = incoming_candidate.source_dataset_id
        source_reference_requires_create = incoming_candidate.requires_create
        reason = (
            "Use this reviewed source record only when Impodo creates a new record."
        )
    else:
        raise ValueError("Choose a supported create-only provider")
    value_hash = content_hash(
        {
            "model": model,
            "field": field_name,
            "type": current.field_type,
            "provider": provider_kind,
            "value": protected_value,
            "source_field": source_field_name,
            "reference_choice": selected_reference_choice_hash,
            "incoming_reference_choice": selected_incoming_reference_choice_hash,
        }
    )
    decision = DestinationCreateFieldDecision(
        dataset_id=current.dataset_id,
        model=model,
        model_label=match.model_label,
        field_name=field_name,
        field_label=current.field_label or field_name,
        field_type=current.field_type,
        provider_kind=provider_kind,
        decision_kind="review",
        reason=reason,
        field_contract_hash=current.field_contract_hash,
        value_hash=value_hash,
        reviewed=True,
        source_field_name=source_field_name,
        related_model=related_model,
        related_identity_fields=related_identity_fields,
        source_dataset_id=source_dataset_id,
        source_reference_requires_create=source_reference_requires_create,
    )
    protected = replace(
        current,
        value=protected_value,
        display_value=display_value,
        value_hash=value_hash,
        provider_kind=provider_kind,
        source_field_name=source_field_name,
        incoming_reference_choice_hash=selected_incoming_reference_choice_hash,
    )
    decisions_by_key = {item.key: item for item in plan.create_field_decisions}
    decisions_by_key[key] = decision
    values_by_key = {item.key: item for item in evidence.values}
    values_by_key[key] = protected
    rotated = replace(
        evidence,
        evidence_id=str(uuid4()),
        values=tuple(sorted(values_by_key.values(), key=lambda item: item.key)),
        recorded_at=datetime.now(UTC),
    )
    models = tuple(
        replace(
            item,
            unresolved_create_fields=tuple(
                name for name in item.unresolved_create_fields
                if item.model != model or name != field_name
            ),
        )
        for item in plan.model_matches
    )
    return replace(
        plan,
        model_matches=models,
        create_field_decisions=tuple(
            sorted(decisions_by_key.values(), key=lambda item: item.key)
        ),
        create_field_evidence_id=rotated.evidence_id,
        create_field_evidence_hash=rotated.content_hash,
        protected_create_field_artifact_hash=None,
        create_field_evidence=rotated,
    )


def _require_create_field_evidence(
    plan: DestinationMatchPlan,
    evidence: DestinationCreateFieldEvidence,
) -> None:
    if plan.create_field_evidence is not None or (
        plan.create_field_evidence_id != evidence.evidence_id
        or plan.create_field_evidence_hash != evidence.content_hash
        or evidence.workspace_id != plan.workspace_id
        or evidence.source_selection_hash != plan.source_selection_hash
        or evidence.source_schema_hash != plan.source_schema_hash
        or evidence.destination_target_hash != plan.destination_target_hash
        or evidence.destination_read_principal_hash
        != plan.destination_read_principal_hash
        or evidence.destination_read_context_hash != plan.destination_read_context_hash
        or evidence.destination_schema_snapshot_hash
        != plan.destination_schema_snapshot_hash
    ):
        raise ValueError("Destination create-field evidence no longer matches")


def _valid_fixed_create_value(
    evidence: DestinationCreateFieldEvidenceValue,
    value: _FixedCreateValue,
) -> bool:
    field_type = evidence.field_type
    if field_type == "boolean":
        return isinstance(value, bool)
    if field_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if field_type in {"float", "monetary"}:
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and isfinite(value)
        )
    if field_type == "selection":
        return isinstance(value, str) and value in {
            key for key, _label in evidence.selection
        }
    if field_type in {"char", "text", "html", "date", "datetime"}:
        return isinstance(value, str) and bool(value.strip())
    return False


def _fixed_display_value(
    evidence: DestinationCreateFieldEvidenceValue,
    value: _FixedCreateValue,
) -> str:
    if evidence.field_type == "boolean":
        return "Yes" if value else "No"
    if evidence.field_type == "selection":
        label = next(
            label for key, label in evidence.selection if key == str(value)
        )
        return f"{label} ({value})"
    return str(value)


def carry_destination_create_field_reviews(
    fresh: DestinationMatchPlan,
    approved: DestinationMatchPlan,
    approved_evidence: DestinationCreateFieldEvidence | None = None,
) -> DestinationMatchPlan:
    """Carry field-scope and create-value reviews only while evidence still matches."""

    if (
        fresh.workspace_id != approved.workspace_id
        or fresh.source_selection_hash != approved.source_selection_hash
        or fresh.source_schema_hash != approved.source_schema_hash
        or fresh.destination_target_hash != approved.destination_target_hash
        or fresh.destination_read_principal_hash
        != approved.destination_read_principal_hash
        or fresh.destination_read_context_hash != approved.destination_read_context_hash
    ):
        return fresh
    approved_models = {item.model: item for item in approved.model_matches}
    carried_models: list[DestinationModelMatch] = []
    for current in fresh.model_matches:
        prior = approved_models.get(current.model)
        if prior is None:
            carried_models.append(current)
            continue
        missing = set(current.missing_fields)
        incompatible = set(current.incompatible_fields)
        excluded_missing = {
            field_name
            for field_name in prior.excluded_missing_fields
            if field_name in missing
        }
        excluded_incompatible = {
            field_name
            for field_name in prior.excluded_incompatible_fields
            if field_name in incompatible
        }
        missing.difference_update(excluded_missing)
        incompatible.difference_update(excluded_incompatible)
        carried_models.append(
            replace(
                current,
                missing_fields=tuple(sorted(missing)),
                incompatible_fields=tuple(sorted(incompatible)),
                excluded_missing_fields=tuple(sorted(excluded_missing)),
                excluded_incompatible_fields=tuple(sorted(excluded_incompatible)),
            )
        )
    fresh = replace(fresh, model_matches=tuple(carried_models))
    approved_by_key = {item.key: item for item in approved.create_field_decisions}
    fresh_by_key = {item.key: item for item in fresh.create_field_decisions}
    fresh_evidence = fresh.create_field_evidence
    fresh_values = (
        {item.key: item for item in fresh_evidence.values}
        if fresh_evidence is not None
        else {}
    )
    approved_values = (
        {item.key: item for item in approved_evidence.values}
        if approved_evidence is not None
        else {}
    )
    for key, prior in approved_by_key.items():
        if not prior.reviewed:
            continue
        current = fresh_by_key.get(key)
        if current is not None:
            if (
                prior.provider_kind == current.provider_kind
                and prior.field_contract_hash == current.field_contract_hash
                and prior.value_hash == current.value_hash
            ):
                fresh_by_key[key] = replace(current, reviewed=True)
            continue
        if prior.provider_kind not in {
            "fixed_value", "source_field", "existing_reference",
            "incoming_reference",
        }:
            continue
        requirement = fresh_values.get(key)
        protected = approved_values.get(key)
        if (
            requirement is None
            or protected is None
            or requirement.field_contract_hash != prior.field_contract_hash
            or protected.field_contract_hash != prior.field_contract_hash
            or protected.value_hash != prior.value_hash
            or protected.provider_kind != prior.provider_kind
            or (
                prior.provider_kind == "existing_reference"
                and not any(
                    candidate.odoo_id == protected.value
                    and candidate.target_binding_hash
                    == next(
                        (
                            approved_candidate.target_binding_hash
                            for approved_candidate in protected.reference_candidates
                            if approved_candidate.odoo_id == protected.value
                        ),
                        "",
                    )
                    for candidate in requirement.reference_candidates
                )
            )
            or (
                prior.provider_kind == "incoming_reference"
                and (
                    protected.incoming_reference_choice_hash is None
                    or not any(
                        candidate.choice_hash
                        == protected.incoming_reference_choice_hash
                        and candidate.source_dataset_id
                        == prior.source_dataset_id
                        and candidate.requires_create
                        == prior.source_reference_requires_create
                        for candidate in requirement.incoming_reference_candidates
                    )
                )
            )
        ):
            continue
        fresh_by_key[key] = prior
        fresh_values[key] = replace(
            protected,
            dataset_id=requirement.dataset_id,
            source_candidates=requirement.source_candidates,
            selection=requirement.selection,
            reference_candidates=requirement.reference_candidates,
            incoming_reference_candidates=(
                requirement.incoming_reference_candidates
            ),
        )
    carried = tuple(sorted(fresh_by_key.values(), key=lambda item: item.key))
    resolved_by_model: dict[str, set[str]] = {}
    for item in carried:
        if item.reviewed:
            resolved_by_model.setdefault(item.model, set()).add(item.field_name)
    models = tuple(
        replace(
            item,
            unresolved_create_fields=tuple(
                field_name
                for field_name in item.unresolved_create_fields
                if field_name not in resolved_by_model.get(item.model, set())
            ),
        )
        for item in fresh.model_matches
    )
    if fresh_evidence is not None and fresh_values:
        fresh_evidence = replace(
            fresh_evidence,
            values=tuple(sorted(fresh_values.values(), key=lambda item: item.key)),
        )
    return replace(
        fresh,
        model_matches=models,
        create_field_decisions=carried,
        create_field_evidence_hash=(
            fresh_evidence.content_hash if fresh_evidence is not None else None
        ),
        create_field_evidence=fresh_evidence,
    )
