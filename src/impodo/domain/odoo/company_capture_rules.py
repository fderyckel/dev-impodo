"""Version-qualified exceptions to metadata-driven company field semantics.

Keep model-specific knowledge here, not in the capture engine. Unqualified
editable projections are observed per company, never assumed to be global.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from impodo.domain.odoo.company_transfer import (
    OdooCompanyScopedFieldRule,
    OdooCompanyTransferScopeError,
    OdooCompanyValueScope,
    qualify_account_code_context,
)
from impodo.domain.shared.models import FieldMetadata


@dataclass(frozen=True, slots=True)
class _QualifiedFieldRule:
    required_metadata: tuple[str, ...]
    qualify: Callable[[int, Mapping[str, FieldMetadata]], OdooCompanyScopedFieldRule]


# Only semantics that were independently qualified need a native exception.
# The shared planner, collector, adapter and publication contract do not
# branch on the model name.
_QUALIFIED_FIELDS = {
    ("account.account", "code"): _QualifiedFieldRule(
        ("code_store", "company_ids"),
        qualify_account_code_context,
    ),
}


def select_company_value_scope(
    major: int,
    model: str,
    field: FieldMetadata,
    fields: Mapping[str, FieldMetadata],
    membership_field: str | None,
) -> OdooCompanyValueScope:
    """Apply verified native exceptions, otherwise classify from live metadata."""
    entry = _QUALIFIED_FIELDS.get((model, field.name))
    if entry is not None:
        rule = entry.qualify(major, fields)
        if rule.membership_field != membership_field:
            raise OdooCompanyTransferScopeError(
                "The qualified field requires its verified company membership."
            )
        return rule.value_scope
    if field.stored is not True or field.related is True:
        return OdooCompanyValueScope.COMPANY
    return OdooCompanyValueScope.SHARED


def company_rule_metadata_fields(
    model: str, field_names: tuple[str, ...]
) -> tuple[str, ...]:
    """Return extra field shapes required by qualified semantic exceptions."""
    return tuple(
        sorted(
            {
                name
                for field in field_names
                if (entry := _QUALIFIED_FIELDS.get((model, field))) is not None
                for name in entry.required_metadata
            }
        )
    )
