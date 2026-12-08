"""Verified active-company choices and hierarchy for multi-company transfer.

Discovery helps the operator choose a source scope. An independently checked
choice confirms the exact selected company hierarchy and read identity, but
does not authorize business-record capture or writes.
See docs/plans/36-multi-company-odoo-transfer.md.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum

from impodo.domain.odoo.company import (
    MAX_ODOO_COMPANY_CONTEXTS,
    OdooCompanySelection,
    odoo_company_context_hash,
)
from impodo.domain.odoo.compatibility import (
    OdooOperation,
    OdooReleaseStage,
    assess_odoo_operation,
)
from impodo.domain.odoo.field_capabilities import (
    OdooScalarFieldShape,
    is_editable_scalar_projection,
)
from impodo.domain.project.foundation import require_hash
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.models import OdooReadIdentity, ProtectedOdooReadContext


class OdooCompanyTransferScopeError(ValueError):
    """Company evidence or a proposed company choice is incomplete."""


def qualified_company_transfer_major(reported_version: str) -> int:
    """Admit only the final Odoo series covered by the company qualification."""
    decision = assess_odoo_operation(reported_version, OdooOperation.CAPTURE_SOURCE)
    version = decision.version
    if (
        not decision.allowed
        or version.major not in (19, 20)
        or version.series not in ("19.0", "20.0")
        or version.release_stage is not OdooReleaseStage.FINAL
    ):
        raise OdooCompanyTransferScopeError(
            "Multi-company transfer needs a supported final Odoo 19 or Odoo 20 version."
        )
    return version.major


@dataclass(frozen=True, slots=True)
class OdooCompanyHierarchyEntry:
    """One accessible active company and its observed parent and root IDs."""

    company: OdooCompanySelection
    parent_company_id: int | None
    root_company_id: int

    def __post_init__(self) -> None:
        company_id = self.company.company_id
        parent = self.parent_company_id
        root = self.root_company_id
        if (
            type(root) is not int
            or root <= 0
            or (parent is not None and (type(parent) is not int or parent <= 0))
            or parent == company_id
            or ((parent is None) != (root == company_id))
        ):
            raise OdooCompanyTransferScopeError("Odoo company hierarchy is invalid.")


@dataclass(frozen=True, slots=True)
class OdooCompanyTransferAccess:
    """A bounded active-company hierarchy bound to one verified read identity."""

    odoo_major: int
    identity: OdooReadIdentity
    context: ProtectedOdooReadContext
    companies: tuple[OdooCompanyHierarchyEntry, ...]

    def __post_init__(self) -> None:
        allowed = self.context.allowed_company_ids
        ids = tuple(entry.company.company_id for entry in self.companies)
        if (
            type(self.odoo_major) is not int
            or self.odoo_major not in (19, 20)
            or not 1 <= len(allowed) <= MAX_ODOO_COMPANY_CONTEXTS
            or any(type(item) is not int or item <= 0 for item in allowed)
            or len(set(allowed)) != len(allowed)
            or type(self.context.primary_company_id) is not int
            or self.context.primary_company_id != allowed[0]
            or ids != tuple(sorted(set(ids)))
            or set(ids) != set(allowed)
            or any(entry.company.target_hash != self.identity.target_hash for entry in self.companies)
            or "res.company" not in self.identity.readable_models
            or self.identity.context_hash != odoo_company_context_hash(allowed[0], allowed)
        ):
            raise OdooCompanyTransferScopeError("Odoo active-company evidence is incomplete.")
        by_id = {entry.company.company_id: entry for entry in self.companies}
        for entry in self.companies:
            parent = by_id.get(entry.parent_company_id) if entry.parent_company_id else None
            if parent is not None and parent.root_company_id != entry.root_company_id:
                raise OdooCompanyTransferScopeError("Odoo company hierarchy is inconsistent.")
        # A parent can be unavailable to the reader. Retain that fact for the
        # choice, but do not accept contradictory or cyclic visible evidence.
        for entry in self.companies:
            seen: set[int] = set()
            current = entry
            while current.parent_company_id in by_id:
                company_id = current.company.company_id
                if company_id in seen:
                    raise OdooCompanyTransferScopeError("Odoo company hierarchy contains a cycle.")
                seen.add(company_id)
                parent_id = current.parent_company_id
                if parent_id is None:
                    break
                current = by_id[parent_id]

    def choose_company_context(self, selected_ids: Sequence[int]) -> tuple[int, ...]:
        """Return a proposed canonical context; re-probe it before using it.

        A selected branch needs a known active accessible ancestry, even when
        the operator does not include those ancestors in the migration.
        """
        ids = tuple(selected_ids)
        by_id = {entry.company.company_id: entry for entry in self.companies}
        if (
            not ids
            or any(type(item) is not int or item <= 0 for item in ids)
            or len(set(ids)) != len(ids)
            or any(item not in by_id for item in ids)
        ):
            raise OdooCompanyTransferScopeError("Choose available active Odoo companies.")
        for company_id in ids:
            entry = by_id[company_id]
            current = entry
            while current.parent_company_id is not None:
                parent = by_id.get(current.parent_company_id)
                if parent is None:
                    raise OdooCompanyTransferScopeError(
                        f"{entry.company.name}: the company hierarchy is not available to this user."
                    )
                current = parent
        primary = self.context.primary_company_id
        if primary not in ids:
            primary = min(ids)
        return (primary, *sorted(item for item in ids if item != primary))


@dataclass(frozen=True, slots=True)
class OdooVerifiedCompanyChoice:
    """The explicit subset, independently read in its exact ordered context."""

    database_scope_hash: str
    discovery: OdooCompanyTransferAccess = field(repr=False)
    selected: OdooCompanyTransferAccess = field(repr=False)

    def __post_init__(self) -> None:
        require_hash(self.database_scope_hash, "database_scope_hash")
        discovery = self.discovery
        selected = self.selected
        ids = selected.context.allowed_company_ids
        expected = discovery.choose_company_context(ids)
        expected_identity = replace(
            discovery.identity,
            context_hash=odoo_company_context_hash(expected[0], expected),
            observed_at=selected.identity.observed_at,
        )
        if (
            ids != expected
            or discovery.identity.readable_models != ("res.company",)
            or selected.odoo_major != discovery.odoo_major
            or selected.identity != expected_identity
            or selected.companies != tuple(
                entry for entry in discovery.companies
                if entry.company.company_id in expected
            )
        ):
            raise OdooCompanyTransferScopeError(
                "Odoo company access changed. Check the source companies again."
            )


    @classmethod
    def from_protected_payload(cls, value: object) -> OdooVerifiedCompanyChoice:
        """Rebuild exactly the authenticated choice stored in protected evidence."""
        try:
            if not isinstance(value, dict):
                raise TypeError("choice shape")
            choice = cls(
                database_scope_hash=value["database_scope_hash"],
                discovery=_decode_access(value["discovery"]),
                selected=_decode_access(value["selected"]),
            )
            if canonical_json(asdict(choice)) != canonical_json(value):
                raise ValueError("choice shape")
            return choice
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise OdooCompanyTransferScopeError("Stored verified company choice is invalid.") from error


def _decode_access(payload: dict) -> OdooCompanyTransferAccess:
    identity = payload["identity"]
    context = payload["context"]
    return OdooCompanyTransferAccess(
        odoo_major=payload["odoo_major"],
        identity=OdooReadIdentity(**{
            **identity, "readable_models": tuple(identity["readable_models"]),
        }),
        context=ProtectedOdooReadContext(
            primary_company_id=context["primary_company_id"],
            allowed_company_ids=tuple(context["allowed_company_ids"]),
        ),
        companies=tuple(
            OdooCompanyHierarchyEntry(
                company=OdooCompanySelection(**item["company"]),
                parent_company_id=item["parent_company_id"],
                root_company_id=item["root_company_id"],
            )
            for item in payload["companies"]
        ),
    )


class OdooCompanyValueScope(StrEnum):
    """Company context needed to interpret a qualified business field."""

    SHARED = "SHARED"
    COMPANY = "COMPANY"
    ROOT_COMPANY = "ROOT_COMPANY"


@dataclass(frozen=True, slots=True)
class OdooCompanyScopedFieldRule:
    """One version-qualified field and the relation that expresses membership."""

    odoo_major: int
    model: str
    field: str
    value_scope: OdooCompanyValueScope
    membership_field: str


def qualify_account_code_context(
    odoo_major: int, fields: Mapping[str, OdooScalarFieldShape],
) -> OdooCompanyScopedFieldRule:
    """Require the exposed account code and membership metadata on both majors.

    The public code description is not marked company-dependent, but both
    qualified versions resolve it through the current root company. Never
    infer a global value from that flag or select the raw property storage.
    """
    code = fields.get("code")
    storage = fields.get("code_store")
    membership = fields.get("company_ids")
    if (
        type(odoo_major) is not int
        or odoo_major not in (19, 20)
        or code is None
        or code.type != "char"
        or not is_editable_scalar_projection(code)
        or storage is None
        or storage.type != "char"
        or storage.stored is not True
        or storage.company_dependent is not True
        or membership is None
        or membership.type != "many2many"
        or membership.relation != "res.company"
        or membership.stored is not True
        or membership.readonly is not False
        or membership.company_dependent is not False
        or membership.exportable is not True
    ):
        raise OdooCompanyTransferScopeError(
            "The current Odoo fields do not qualify company-specific account codes."
        )
    return OdooCompanyScopedFieldRule(
        odoo_major, "account.account", "code",
        OdooCompanyValueScope.ROOT_COMPANY, "company_ids",
    )


@dataclass(frozen=True, slots=True, order=True)
class OdooAccountRootCode:
    """One reviewed nonblank account code for a destination root company."""

    root_company_id: int
    code: str


_ACCOUNT_CODE = re.compile(r"[A-Za-z0-9.-]{1,64}")


def require_reviewed_account_root_codes(
    access: OdooCompanyTransferAccess,
    *,
    selected_company_ids: Sequence[int],
    member_company_ids: Sequence[int],
    codes_by_company: Mapping[int, str | None],
) -> tuple[OdooAccountRootCode, ...]:
    """Validate complete code intent for every proposed direct membership.

    This is a local planning prerequisite, not proof of complete source or
    destination membership, uniqueness, root impact, approval or authority.
    Odoo 20 can accept an account with a missing code for one of its companies;
    the proposed write must never rely on that behaviour.
    """
    selected = access.choose_company_context(selected_company_ids)
    members = access.choose_company_context(member_company_ids)
    if (
        not set(members).issubset(selected)
        or any(type(item) is not int for item in codes_by_company)
        or set(codes_by_company) != set(members)
    ):
        raise OdooCompanyTransferScopeError(
            "Review the account code for every company assigned to this account."
        )
    entries = {entry.company.company_id: entry for entry in access.companies}
    root_codes: dict[int, str] = {}
    for company_id in members:
        entry = entries[company_id]
        code = codes_by_company[company_id]
        if not isinstance(code, str) or _ACCOUNT_CODE.fullmatch(code) is None:
            raise OdooCompanyTransferScopeError(
                f"{entry.company.name}: enter a valid account code."
            )
        old_code = root_codes.setdefault(entry.root_company_id, code)
        if old_code != code:
            raise OdooCompanyTransferScopeError(
                f"{entry.company.name}: companies with the same root must use the same account code."
            )
    return tuple(
        OdooAccountRootCode(root_id, code) for root_id, code in sorted(root_codes.items())
    )
