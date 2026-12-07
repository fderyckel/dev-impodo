"""Review proposed scalar effects in an authenticated, mapped company record.

This is a protected source-only review. It neither reads destination values
nor proves that a shared or root-scoped change is authorized outside the
selection. Actual destination comparison, impact and approval come later.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum

from impodo.domain.odoo.company_projection_mapping import (
    CompanyMappedProjectionContext,
    CompanyProjectionMapping,
)
from impodo.domain.odoo.company_source_projection import (
    CompanyLogicalRecord,
    CompanyRecordOrigin,
)
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo_source_capture import CaptureScalar
from impodo.domain.project.foundation import MigrationFoundationError


class CompanySourceValueIssue(StrEnum):
    """Reasons a proposed scalar effect cannot be carried into group review."""

    CONFLICTING_ROOT_VALUES = "CONFLICTING_ROOT_VALUES"
    BLANK_ROOT_VALUE = "BLANK_ROOT_VALUE"


@dataclass(frozen=True, slots=True, repr=False)
class CompanySourceValueObservation:
    """One captured value and the exact observed contexts contributing to it."""

    source_context_hashes: tuple[str, ...]
    value: CaptureScalar

    def __repr__(self) -> str:
        return "<CompanySourceValueObservation protected>"


@dataclass(frozen=True, slots=True, repr=False)
class CompanySourceValueEffect:
    """One proposed field effect across its actual destination scope.

    The scope identifier is absent for shared fields, the mapped company for
    company-scoped fields, and the mapped root for root-scoped fields. For a
    conflicting effect, each distinct value retains its observed contexts;
    there is no arbitrary winner.
    """

    field_name: str
    field_type: str
    value_scope: OdooCompanyValueScope
    destination_scope_id: int | None
    source_context_hashes: tuple[str, ...]
    observations: tuple[CompanySourceValueObservation, ...]
    issues: tuple[CompanySourceValueIssue, ...] = ()

    def __repr__(self) -> str:
        return "<CompanySourceValueEffect protected>"

    @property
    def proposed_value(self) -> CaptureScalar:
        """Return the observed proposal, including a permitted explicit blank."""
        if self.issues or len(self.observations) != 1:
            raise MigrationFoundationError(
                "Resolve the company source-value review issues first"
            )
        return self.observations[0].value


@dataclass(frozen=True, slots=True, repr=False)
class CompanySourceValueReview:
    """Protected source intent, bound to one logical origin and mapped scope."""

    origin: CompanyRecordOrigin
    mapping_hash: str
    effects: tuple[CompanySourceValueEffect, ...]

    def __repr__(self) -> str:
        return "<CompanySourceValueReview protected>"

    @property
    def has_blocking_issues(self) -> bool:
        """Distinguish valid proposals from incomplete or conflicting intent."""
        return any(effect.issues for effect in self.effects)


def review_company_source_values(
    logical: CompanyLogicalRecord,
    mapping: CompanyProjectionMapping,
) -> CompanySourceValueReview:
    """Fold verified, typed values by actual mapped effect, not by visibility.

    The caller has authenticated the capture and checked the model/mapping
    once. Check the accepting bindings and each observed context again while
    folding this row. A missing observation never contributes a blank value.
    Shared scalar data is retained once per field. Scoped data is visited
    only for the observed contexts, with no record-by-company cross-product
    over unavailable contexts.
    """
    model = logical.model
    manifest = model.manifest
    if (
        manifest.scope_hash != mapping.source_scope_hash
        or model.source_package_hash != mapping.source_package_hash
        or model.acceptance_request_hash != mapping.acceptance_request_hash
    ):
        raise MigrationFoundationError(
            "Company source-value review needs the accepted source and mapping"
        )
    rules = tuple(
        (name, field_type, OdooCompanyValueScope(scope))
        for name, field_type, scope in manifest.scalar_rules
    )
    shared = dict(logical.shared_values)
    if tuple(name for name, _ in logical.shared_values) != tuple(
        name for name, _, scope in rules if scope is OdooCompanyValueScope.SHARED
    ):
        raise MigrationFoundationError("Company shared-value evidence is incomplete")
    contexts = _observed_values(logical, mapping)
    context_hashes = tuple(context.source.context_hash for context, _ in contexts)
    effects: list[CompanySourceValueEffect] = []
    for name, field_type, scope in rules:
        if scope is OdooCompanyValueScope.SHARED:
            effects.append(
                CompanySourceValueEffect(
                    name,
                    field_type,
                    scope,
                    None,
                    context_hashes,
                    (CompanySourceValueObservation(context_hashes, shared[name]),),
                )
            )
        else:
            effects.extend(_scoped_effects(name, field_type, scope, contexts))
    return CompanySourceValueReview(
        logical.origin, mapping.content_hash, tuple(effects)
    )


def _observed_values(
    logical: CompanyLogicalRecord,
    mapping: CompanyProjectionMapping,
) -> tuple[tuple[CompanyMappedProjectionContext, dict[str, CaptureScalar]], ...]:
    contexts = []
    previous_ordinal = -1
    for record in logical.visible_records():
        context = mapping.context_for(record.context.context_hash)
        if (
            context.source != record.context
            or context.source.ordinal <= previous_ordinal
            or tuple(name for name, _ in record.observation.values)
            != logical.model.manifest.scoped_fields
        ):
            raise MigrationFoundationError(
                "Company scoped-value evidence is incomplete or changed"
            )
        previous_ordinal = context.source.ordinal
        contexts.append((context, dict(record.observation.values)))
    if not contexts:
        raise MigrationFoundationError("Company source-value visibility is incomplete")
    return tuple(contexts)


def _scoped_effects(
    name: str,
    field_type: str,
    scope: OdooCompanyValueScope,
    contexts: tuple[
        tuple[CompanyMappedProjectionContext, dict[str, CaptureScalar]], ...
    ],
) -> tuple[CompanySourceValueEffect, ...]:
    by_scope: dict[int, list[tuple[str, CaptureScalar]]] = defaultdict(list)
    for context, values in contexts:
        scope_id = (
            context.destination_root_company_id
            if scope is OdooCompanyValueScope.ROOT_COMPANY
            else context.destination_company.company_id
        )
        by_scope[scope_id].append((context.source.context_hash, values[name]))
    return tuple(
        _scoped_effect(name, field_type, scope, scope_id, values)
        for scope_id, values in by_scope.items()
    )


def _scoped_effect(
    name: str,
    field_type: str,
    scope: OdooCompanyValueScope,
    scope_id: int,
    values: list[tuple[str, CaptureScalar]],
) -> CompanySourceValueEffect:
    # Capture and acceptance already validated and normalized these scalar
    # types. Use the same exact typed equality as root-consistency capture,
    # without coercion (in particular False is a real boolean value).
    by_value: dict[CaptureScalar, list[str]] = defaultdict(list)
    for context_hash, value in values:
        by_value[value].append(context_hash)
    issues = []
    if scope is OdooCompanyValueScope.ROOT_COMPANY:
        if len(by_value) > 1:
            issues.append(CompanySourceValueIssue.CONFLICTING_ROOT_VALUES)
        # The current qualified root-scoped field contract is for identity
        # values. Both majors need nonblank root intent, even when a native
        # create operation would accept an incomplete value.
        if any(
            value is None or isinstance(value, str) and not value.strip()
            for value in by_value
        ):
            issues.append(CompanySourceValueIssue.BLANK_ROOT_VALUE)
    return CompanySourceValueEffect(
        name,
        field_type,
        scope,
        scope_id,
        tuple(context_hash for context_hash, _ in values),
        tuple(
            CompanySourceValueObservation(tuple(hashes), value)
            for value, hashes in by_value.items()
        ),
        tuple(issues),
    )
