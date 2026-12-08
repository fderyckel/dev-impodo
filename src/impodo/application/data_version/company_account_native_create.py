"""Prepare the qualified native Account load shape for one group CREATE owner.

This adapter is deliberately separate from the model-neutral shared capture,
matching and compilation engine. Its candidate carries no execution authority:
a later shared compiler, preflight, exact-context write-key review, scheduler,
journal and independent read-back still have to admit it.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from impodo.application.data_version.company_group_operation_ownership import (
    CompanyGroupOperationOwnershipCandidate,
    CompanyLogicalOperationOwner,
)
from impodo.domain.odoo.company import odoo_company_context_hash
from impodo.domain.odoo.company_group_review_decisions import (
    CompanyLogicalReviewStatus,
    CompanyReviewEffectAction,
)
from impodo.domain.odoo.company_group_value_review import CompanyScalarComparisonStatus
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_transfer import (
    OdooCompanyTransferScopeError,
    OdooCompanyValueScope,
    qualified_company_transfer_major,
    qualify_account_code_context,
    require_reviewed_account_root_codes,
)
from impodo.domain.odoo.contracts import MetadataSnapshot, metadata_snapshot_payload
from impodo.domain.odoo.field_capabilities import is_editable_scalar_field
from impodo.domain.project.foundation import require_aware, require_hash
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.models import FieldMetadata, OdooReadIdentity

_MODEL = "account.account"
_MAPPING_MODEL = "account.code.mapping"
_LOAD_FIELDS = (
    "id",
    "name",
    "account_type",
    "company_ids/.id",
    "code_mapping_ids/company_id/.id",
    "code_mapping_ids/code",
)
_SCALAR_RULES = (
    ("account_type", "selection", OdooCompanyValueScope.SHARED.value),
    ("code", "char", OdooCompanyValueScope.ROOT_COMPANY.value),
    ("name", "char", OdooCompanyValueScope.SHARED.value),
)
_MEMBERSHIP_RULE = ("company_ids", "many2many", "res.company", None)
# Restrict the first capability to ordinary expense, revenue and current-asset
# accounts. Bank and credit-card creation can generate journals, and other
# standard or custom account types require separate native qualification.
_ACCOUNT_TYPES = frozenset({"asset_current", "expense", "income"})
_EXTERNAL_ID = re.compile(r"impodo_[0-9a-f]{12}\.account_account_[0-9a-f]{24}")
_MAX_BODY_BYTES = 1024 * 1024
_CAPABILITY_VERSION = 1


@dataclass(frozen=True, slots=True, repr=False)
class CompanyAccountCreateCandidate:
    """Value-free receipt identifying a qualified, still unapproved intent."""

    owner_key: str
    owner_decision_hash: str
    operation_ownership_hash: str
    mapping_hash: str
    destination_binding_hash: str
    destination_target_hash: str
    destination_context_hash: str
    destination_read_principal_hash: str
    destination_read_permission_hash: str
    metadata_hash: str
    native_intent_hash: str
    odoo_major: int
    membership_count: int
    logical_record_count: int = 1
    capability_version: int = _CAPABILITY_VERSION

    def __repr__(self) -> str:
        return "<CompanyAccountCreateCandidate protected>"


@dataclass(frozen=True, slots=True, repr=False)
class PreparedCompanyAccountCreate:
    """One native import intent over a reviewed logical owner, not a write."""

    candidate: CompanyAccountCreateCandidate
    _company_ids: tuple[int, ...] = field(repr=False)
    _data: tuple[tuple[str, ...], ...] = field(repr=False)

    @property
    def model(self) -> str:
        """Return the qualified native model, not an authorization scope."""
        return _MODEL

    @property
    def method(self) -> str:
        """Return the qualified continuation-import method."""
        return "load"

    def native_payload(self) -> dict[str, object]:
        """Return fresh protected transport inputs, not permission to send them."""
        payload = _native_payload(self._company_ids, self._data)
        if (
            not self._company_ids
            or self.candidate.membership_count != len(self._company_ids)
            or self.candidate.logical_record_count != 1
            or self.candidate.capability_version != _CAPABILITY_VERSION
            or self.candidate.destination_context_hash
            != odoo_company_context_hash(self._company_ids[0], self._company_ids)
            or content_hash(payload) != self.candidate.native_intent_hash
        ):
            raise OdooCompanyTransferScopeError("Prepared Account intent changed.")
        return payload

    def protected_readback_rows(
        self,
    ) -> tuple[tuple[int, ...], tuple[tuple[str, ...], ...]]:
        """Return the hash-checked immutable inputs for independent verification."""
        self.native_payload()
        return self._company_ids, self._data

    def __repr__(self) -> str:
        return "<PreparedCompanyAccountCreate protected>"


def _native_payload(
    company_ids: tuple[int, ...], data: tuple[tuple[str, ...], ...]
) -> dict[str, object]:
    return {
        "fields": list(_LOAD_FIELDS),
        "data": [list(row) for row in data],
        "context": {
            "allowed_company_ids": list(company_ids),
            "active_test": False,
            "import_file": True,
        },
    }


def _require_metadata(
    mapping: CompanyProjectionMapping,
    metadata: MetadataSnapshot,
    identity: OdooReadIdentity,
    *,
    company_ids: tuple[int, ...],
) -> tuple[Mapping[str, FieldMetadata], str]:
    """Fence the precise target, ordered context and observed native field shape."""
    destination = mapping.destination_choice.selected
    major = qualified_company_transfer_major(metadata.fingerprint.odoo_version)
    context_hash = odoo_company_context_hash(company_ids[0], company_ids)
    require_hash(identity.permission_hash, "account_create_read_permission_hash")
    require_aware(datetime.fromisoformat(identity.observed_at), "observed_at")
    readable = tuple(sorted((_MODEL, _MAPPING_MODEL, "res.company")))
    if (
        major != destination.odoo_major
        or metadata.fingerprint.target_hash != destination.identity.target_hash
        or identity.target_hash != destination.identity.target_hash
        or identity.principal_hash != destination.identity.principal_hash
        or identity.context_hash != context_hash
        or identity.readable_models != readable
        or metadata.fingerprint.connection_mode not in ("LOCAL", "REMOTE")
        or not metadata.fingerprint.database
        or not metadata.complete
        or metadata.limitations
    ):
        raise OdooCompanyTransferScopeError(
            "Review the native Account metadata in the exact destination context."
        )
    account = metadata.models.get(_MODEL)
    code_mapping = metadata.models.get(_MAPPING_MODEL)
    if (
        account is None
        or account.model != _MODEL
        or code_mapping is None
        or code_mapping.model != _MAPPING_MODEL
        or any(name != item.name for name, item in account.fields.items())
        or any(name != item.name for name, item in code_mapping.fields.items())
    ):
        raise OdooCompanyTransferScopeError(
            "Native Account code mapping field metadata is incomplete."
        )
    fields = account.fields
    qualify_account_code_context(major, fields)
    name, account_type = fields.get("name"), fields.get("account_type")
    relation = fields.get("code_mapping_ids")
    inverse = code_mapping.fields.get("account_id")
    company = code_mapping.fields.get("company_id")
    code = code_mapping.fields.get("code")
    if (
        name is None
        or name.type != "char"
        or not is_editable_scalar_field(name)
        or account_type is None
        or account_type.type != "selection"
        or not is_editable_scalar_field(account_type)
        or not account_type.selection
        or not _relation_shape(relation, "one2many", _MAPPING_MODEL, stored=True)
        or relation is None
        or relation.relation_field != "account_id"
        or inverse is None
        or inverse.type != "many2one"
        or inverse.relation != _MODEL
        or inverse.stored is not False
        or not _relation_shape(company, "many2one", "res.company", stored=False)
        or code is None
        or code.type != "char"
        or code.stored is not False
        or code.readonly is not False
        or code.company_dependent is not False
        or code.exportable is not True
        or code.related is True
        or (
            code.has_inverse is not True
            and (code.computed is not None or code.has_inverse is not None)
        )
    ):
        raise OdooCompanyTransferScopeError(
            "Current Odoo fields do not qualify the native Account shared-create shape."
        )
    metadata_hash = content_hash(metadata_snapshot_payload(metadata))
    if metadata.content_hash not in (None, metadata_hash):
        raise OdooCompanyTransferScopeError("Native Account metadata hash changed.")
    return fields, metadata_hash


def _relation_shape(
    field: FieldMetadata | None, kind: str, model: str, *, stored: bool
) -> bool:
    return (
        field is not None
        and field.type == kind
        and field.relation == model
        and field.stored is stored
        and field.readonly is False
        and field.related is not True
        and field.company_dependent is False
        and field.exportable is True
    )


def _require_member_contexts(
    owner: CompanyLogicalOperationOwner, mapping: CompanyProjectionMapping
) -> tuple[tuple[int, ...], dict[str, int]]:
    """Use explicit direct root members, never infer membership from visibility."""
    mapping.require_model(owner.origin.model)
    manifest = owner.origin.model.manifest
    if (
        manifest.model != _MODEL
        or manifest.scalar_rules != _SCALAR_RULES
        or manifest.membership_field != "company_ids"
        or manifest.relationship_rules != (_MEMBERSHIP_RULE,)
        or owner.status is not CompanyLogicalReviewStatus.CREATE_CANDIDATE
        or owner.destination_record_id is not None
        or type(owner.origin.row_ordinal) is not int
        or not 1 <= owner.origin.row_ordinal <= manifest.row_count
        or type(owner.origin.record_id) is not int
        or owner.origin.record_id <= 0
        or owner.create_membership_ids is None
        or len(owner.create_membership_ids) < 2
    ):
        raise OdooCompanyTransferScopeError(
            "The first native shared Account create requires explicit root memberships "
            "and only the qualified reviewed fields."
        )
    members = owner.create_membership_ids
    choice = mapping.destination_choice
    company_ids = choice.discovery.choose_company_context(members)
    selected_ids = choice.selected.context.allowed_company_ids
    if members != tuple(sorted(set(members))) or not set(company_ids) <= set(
        selected_ids
    ):
        raise OdooCompanyTransferScopeError(
            "Review the exact Account create membership."
        )
    mapped = {context.source.context_hash: context for context in mapping.contexts}
    contexts = owner.source_context_hashes
    if (
        not contexts
        or len(set(contexts)) != len(contexts)
        or tuple(key for key in mapped if key in contexts) != contexts
    ):
        raise OdooCompanyTransferScopeError("Account owner context evidence changed.")
    roots = {key: mapped[key].destination_root_company_id for key in contexts}
    direct = {
        mapped[key].destination_company.company_id: mapped[
            key
        ].destination_root_company_id
        for key in contexts
        if mapped[key].destination_company.company_id in members
    }
    observed_companies = {
        mapped[key].destination_company.company_id for key in contexts
    }
    # A direct branch membership is not part of this qualified continuation
    # shape. An observed inherited branch is retained, but must have its own
    # directly assigned root in this same reviewed logical owner.
    if (
        direct != {member: member for member in members}
        or set(roots.values()) != set(members)
        or any(
            entry.root_company_id in members
            and entry.company.company_id not in observed_companies
            for entry in choice.discovery.companies
        )
    ):
        raise OdooCompanyTransferScopeError(
            "Account membership/root impact is not bounded by the reviewed selection."
        )
    return company_ids, roots


def _require_values(
    owner: CompanyLogicalOperationOwner, roots: Mapping[str, int]
) -> tuple[str, str, dict[int, str]]:
    """Derive every payload value from exact creation-effect observations."""
    shared: dict[str, str] = {}
    codes: dict[int, str] = {}
    keys = set()
    all_contexts = owner.source_context_hashes
    rules = {name: (kind, scope) for name, kind, scope in _SCALAR_RULES}
    for decision in owner.effects:
        effect = decision.comparison.effect
        root = effect.destination_scope_id
        expected_contexts = (
            tuple(key for key in all_contexts if roots[key] == root)
            if effect.value_scope is OdooCompanyValueScope.ROOT_COMPANY
            else all_contexts
        )
        if (
            decision.effect_key in keys
            or decision.action is not CompanyReviewEffectAction.CREATE_CANDIDATE
            or decision.issues
            or effect.issues
            or len(effect.observations) != 1
            or not expected_contexts
            or effect.source_context_hashes != expected_contexts
            or effect.observations[0].source_context_hashes != expected_contexts
            or rules.get(effect.field_name)
            != (effect.field_type, effect.value_scope.value)
            or decision.comparison.inconsistent_destination_value
            or len(decision.comparison.comparisons) != 1
        ):
            raise OdooCompanyTransferScopeError(
                "Review every native Account create effect."
            )
        require_hash(decision.effect_key, "account_create_effect_key")
        keys.add(decision.effect_key)
        comparison = decision.comparison.comparisons[0]
        value = effect.proposed_value
        if (
            comparison.status is not CompanyScalarComparisonStatus.TARGET_MISSING
            or comparison.destination_value is not None
            or comparison.unavailable_reason is not None
            or comparison.source_context_hashes != expected_contexts
            or comparison.source_value != value
            or not isinstance(value, str)
            or not value.strip()
        ):
            raise OdooCompanyTransferScopeError(
                "Native Account create evidence changed."
            )
        if effect.field_name == "code":
            if root is None or root in codes:
                raise OdooCompanyTransferScopeError("Review one Account code per root.")
            codes[root] = value
        else:
            if root is not None or effect.field_name in shared:
                raise OdooCompanyTransferScopeError(
                    "Account shared effect has overlapping owners."
                )
            shared[effect.field_name] = value
    if set(shared) != {"name", "account_type"} or set(codes) != set(roots.values()):
        raise OdooCompanyTransferScopeError(
            "Review every required Account field and root code."
        )
    return shared["name"], shared["account_type"], codes


def _require_owner_binding(
    owner: CompanyLogicalOperationOwner,
    mapping: CompanyProjectionMapping,
    ownership: CompanyGroupOperationOwnershipCandidate,
) -> None:
    """Rejoin the already checked group owner using its protected ordinal."""
    require_hash(ownership.content_hash, "operation_ownership_hash")
    require_hash(ownership.projection_hash, "company_projection_hash")
    require_hash(owner.owner_key, "logical_account_owner")
    require_hash(owner.decision_hash, "logical_account_decision")
    dataset = owner.origin.model.manifest.dataset_id
    expected_key = content_hash(
        (
            1,
            ownership.projection_hash,
            mapping.content_hash,
            dataset,
            owner.origin.row_ordinal,
        )
    )
    if (
        ownership.mapping_hash != mapping.content_hash
        or owner.owner_key != expected_key
    ):
        raise OdooCompanyTransferScopeError("Native Account owner binding changed.")
    matches = tuple(rows for key, rows in ownership.models if key == dataset)
    if len(matches) != 1:
        raise OdooCompanyTransferScopeError("Native Account owner dataset changed.")
    rows = matches[0]
    position = bisect_left(
        rows, owner.origin.row_ordinal, key=lambda item: item.origin.row_ordinal
    )
    if position >= len(rows) or rows[position] != owner:
        raise OdooCompanyTransferScopeError("Native Account logical owner changed.")


def prepare_company_account_create(
    owner: CompanyLogicalOperationOwner,
    mapping: CompanyProjectionMapping,
    *,
    ownership: CompanyGroupOperationOwnershipCandidate,
    metadata: MetadataSnapshot,
    read_identity: OdooReadIdentity,
    proposed_external_id: str,
) -> PreparedCompanyAccountCreate:
    """Prepare one exact native continuation import without granting write authority.

    The caller must have already validated the group ownership evidence once,
    normally during the group compilation phase. The compiler-supplied
    External ID is still subject to shared duplicate and approval checks.
    This function performs no adapter, database, or Odoo calls.
    """
    _require_owner_binding(owner, mapping, ownership)
    company_ids, roots = _require_member_contexts(owner, mapping)
    fields, metadata_hash = _require_metadata(
        mapping,
        metadata,
        read_identity,
        company_ids=company_ids,
    )
    name, account_type, codes = _require_values(owner, roots)
    # Preserve the exact reviewed strings. Do not normalize a blank, add an
    # inferred code, or create a virtual account-code-mapping record by ID.
    if (
        _EXTERNAL_ID.fullmatch(proposed_external_id) is None
        or account_type not in _ACCOUNT_TYPES
        or account_type not in {key for key, _ in fields["account_type"].selection}
    ):
        raise OdooCompanyTransferScopeError(
            "Native shared Account create needs a qualified account type and compiler External ID."
        )
    try:
        checked_codes = require_reviewed_account_root_codes(
            mapping.destination_choice.discovery,
            selected_company_ids=mapping.destination_choice.selected.context.allowed_company_ids,
            member_company_ids=company_ids,
            codes_by_company=codes,
        )
    except OdooCompanyTransferScopeError as error:
        raise OdooCompanyTransferScopeError(
            "Review every direct member's qualified root code."
        ) from error
    root_codes = {item.root_company_id: item.code for item in checked_codes}
    data = tuple(
        (
            proposed_external_id,
            name,
            account_type,
            ",".join(map(str, company_ids)),
            str(company),
            root_codes[company],
        )
        if ordinal == 0
        else ("", "", "", "", str(company), root_codes[company])
        for ordinal, company in enumerate(company_ids)
    )
    payload = _native_payload(company_ids, data)
    if len(canonical_json(payload).encode("utf-8")) > _MAX_BODY_BYTES:
        raise OdooCompanyTransferScopeError(
            "Native shared Account request is too large."
        )
    candidate = CompanyAccountCreateCandidate(
        owner.owner_key,
        owner.decision_hash,
        ownership.content_hash,
        mapping.content_hash,
        mapping.destination_binding.content_hash,
        read_identity.target_hash,
        read_identity.context_hash,
        read_identity.principal_hash,
        read_identity.permission_hash,
        metadata_hash,
        content_hash(payload),
        mapping.destination_choice.selected.odoo_major,
        len(company_ids),
    )
    return PreparedCompanyAccountCreate(candidate, company_ids, data)
