"""Reconcile matching decisions by the protected logical company-source origin.

This contract folds already checked per-context decisions, never computes a
second portable identity or authorizes a write. Group candidates remain
protected and provisional until the complete model's decisions are reconciled.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from enum import StrEnum

from impodo.domain.odoo.company_source_projection import (
    CompanyLogicalRecord,
    CompanyProjectionModel,
    CompanyRecordOrigin,
)
from impodo.domain.project.foundation import MigrationFoundationError, require_hash
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationIdentityRowEvidence,
    DestinationIdentityStatus,
)


class CompanyContextIdentityStatus(StrEnum):
    """Distinguish checked absence from an unavailable or blocked identity."""

    MATCHED = "MATCHED"
    MISSING = "MISSING"
    AMBIGUOUS = "AMBIGUOUS"
    BLANK = "BLANK"
    SOURCE_DUPLICATE = "SOURCE_DUPLICATE"
    UNAVAILABLE = "UNAVAILABLE"
    UNRESOLVED = "UNRESOLVED"


class CompanyLogicalIdentityStatus(StrEnum):
    """Combined identity disposition; MISSING is not permission to create."""

    MATCHED = "MATCHED"
    MISSING = "MISSING"
    BLOCKED = "BLOCKED"


class CompanyLogicalIdentityIssue(StrEnum):
    """Actionable reasons for withholding a logical destination identity."""

    BLANK_IDENTITY = "BLANK_IDENTITY"
    AMBIGUOUS_IDENTITY = "AMBIGUOUS_IDENTITY"
    DUPLICATE_SOURCE_IDENTITY = "DUPLICATE_SOURCE_IDENTITY"
    UNRESOLVED_CONTEXT = "UNRESOLVED_CONTEXT"
    MIXED_TARGET_AVAILABILITY = "MIXED_TARGET_AVAILABILITY"
    CONFLICTING_TARGETS = "CONFLICTING_TARGETS"
    COLLAPSED_ORIGINS = "COLLAPSED_ORIGINS"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyContextIdentityDecision:
    """One protected checked outcome, keyed by the accepted source context."""

    context_hash: str
    status: CompanyContextIdentityStatus
    destination_record_id: int | None = None

    def __post_init__(self) -> None:
        require_hash(self.context_hash, "source_company_context_hash")
        target = self.destination_record_id
        if (
            not isinstance(self.status, CompanyContextIdentityStatus)
            or (
                self.status is CompanyContextIdentityStatus.MATCHED
                and (type(target) is not int or target <= 0)
            )
            or (
                self.status is not CompanyContextIdentityStatus.MATCHED
                and target is not None
            )
        ):
            raise MigrationFoundationError(
                "Company context identity decision is invalid"
            )

    @classmethod
    def from_match(
        cls, context_hash: str, evidence: DestinationIdentityRowEvidence
    ) -> CompanyContextIdentityDecision:
        """Translate the shared matcher's exact protected row evidence."""
        return cls(
            context_hash,
            _SHARED_IDENTITY_STATUS[evidence.status],
            evidence.target_id,
        )


_SHARED_IDENTITY_STATUS = {
    DestinationIdentityStatus.OMITTED: CompanyContextIdentityStatus.UNRESOLVED,
    DestinationIdentityStatus.SOURCE_BLANK: CompanyContextIdentityStatus.BLANK,
    DestinationIdentityStatus.SOURCE_DUPLICATE: CompanyContextIdentityStatus.SOURCE_DUPLICATE,
    DestinationIdentityStatus.TARGET_MISSING: CompanyContextIdentityStatus.MISSING,
    DestinationIdentityStatus.TARGET_AMBIGUOUS: CompanyContextIdentityStatus.AMBIGUOUS,
    DestinationIdentityStatus.TARGET_UNRESOLVED: CompanyContextIdentityStatus.UNRESOLVED,
    DestinationIdentityStatus.TARGET_UNIQUE: CompanyContextIdentityStatus.MATCHED,
}


@dataclass(frozen=True, slots=True, repr=False)
class CompanyLogicalIdentityDecision:
    """One logical origin and only its observed context decisions.

    Nonobserved company contexts remain unavailable instead of occupying one
    entry per selected company. No proposed target is exposed for a blocked
    logical origin, but its individual protected matches remain reviewable.
    """

    origin: CompanyRecordOrigin
    decisions: tuple[CompanyContextIdentityDecision, ...]
    collapsed: bool = False
    status: CompanyLogicalIdentityStatus = field(init=False)
    issues: tuple[CompanyLogicalIdentityIssue, ...] = field(init=False)
    destination_record_id: int | None = field(init=False)

    def __post_init__(self) -> None:
        statuses = {item.status for item in self.decisions}
        if not statuses or CompanyContextIdentityStatus.UNAVAILABLE in statuses:
            raise MigrationFoundationError(
                "Observed company identity decisions are incomplete"
            )
        ordinal = -1
        for item in self.decisions:
            next_ordinal = self.origin.model.selected_context(item.context_hash).ordinal
            if next_ordinal <= ordinal:
                raise MigrationFoundationError(
                    "Company identity decisions are duplicated or reordered"
                )
            ordinal = next_ordinal
        issues = self._issues(statuses)
        targets = {
            item.destination_record_id
            for item in self.decisions
            if item.status is CompanyContextIdentityStatus.MATCHED
        }
        if len(targets) > 1:
            issues.append(CompanyLogicalIdentityIssue.CONFLICTING_TARGETS)
        if self.collapsed:
            issues.append(CompanyLogicalIdentityIssue.COLLAPSED_ORIGINS)
        status = (
            CompanyLogicalIdentityStatus.BLOCKED
            if issues
            else CompanyLogicalIdentityStatus.MATCHED
            if targets
            else CompanyLogicalIdentityStatus.MISSING
        )
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "issues", tuple(issues))
        object.__setattr__(
            self,
            "destination_record_id",
            next(iter(targets))
            if status is CompanyLogicalIdentityStatus.MATCHED
            else None,
        )

    @staticmethod
    def _issues(
        statuses: set[CompanyContextIdentityStatus],
    ) -> list[CompanyLogicalIdentityIssue]:
        issues = [
            issue
            for status, issue in (
                (
                    CompanyContextIdentityStatus.BLANK,
                    CompanyLogicalIdentityIssue.BLANK_IDENTITY,
                ),
                (
                    CompanyContextIdentityStatus.AMBIGUOUS,
                    CompanyLogicalIdentityIssue.AMBIGUOUS_IDENTITY,
                ),
                (
                    CompanyContextIdentityStatus.SOURCE_DUPLICATE,
                    CompanyLogicalIdentityIssue.DUPLICATE_SOURCE_IDENTITY,
                ),
                (
                    CompanyContextIdentityStatus.UNRESOLVED,
                    CompanyLogicalIdentityIssue.UNRESOLVED_CONTEXT,
                ),
            )
            if status in statuses
        ]
        if {
            CompanyContextIdentityStatus.MATCHED,
            CompanyContextIdentityStatus.MISSING,
        } <= statuses:
            issues.append(CompanyLogicalIdentityIssue.MIXED_TARGET_AVAILABILITY)
        return issues

    def decision_for(self, context_hash: str) -> CompanyContextIdentityDecision:
        """Expose unobserved selection as unavailable without fabricating a match."""
        model = self.origin.model
        context = model.selected_context(context_hash)
        index = bisect_left(
            self.decisions,
            context.ordinal,
            key=lambda item: model.selected_context(item.context_hash).ordinal,
        )
        if (
            index < len(self.decisions)
            and self.decisions[index].context_hash == context_hash
        ):
            return self.decisions[index]
        return CompanyContextIdentityDecision(
            context_hash, CompanyContextIdentityStatus.UNAVAILABLE
        )


class CompanyGroupIdentityReconciler:
    """Fold one verified model's observations without a company cross-product.

    The protected result grows only with logical origins and observed decisions.
    A destination-ID index detects cross-origin collapse in linear time, even
    if the matched context of either origin is already otherwise blocked.
    """

    def __init__(self, model: CompanyProjectionModel) -> None:
        self._model = model
        self._rows: list[CompanyLogicalIdentityDecision] = []
        self._first_target_origin: dict[int, int] = {}
        self._collapsed_origins: set[int] = set()
        self._context_counts = {context.context_hash: 0 for context in model.contexts}
        self._last_record_id = 0
        self._finished: tuple[CompanyLogicalIdentityDecision, ...] | None = None

    def add(
        self,
        logical: CompanyLogicalRecord,
        decisions: Iterable[CompanyContextIdentityDecision],
    ) -> None:
        """Admit exactly one logical origin and its complete checked observations."""
        self.add_origin(logical.origin, logical.visible_contexts, decisions)

    def add_origin(
        self,
        origin: CompanyRecordOrigin,
        visible_contexts: Iterable[str],
        decisions: Iterable[CompanyContextIdentityDecision],
    ) -> None:
        """Use authenticated lightweight origin evidence, never retained scalar rows."""
        if self._finished is not None:
            raise MigrationFoundationError(
                "Company identity reconciliation is already complete"
            )
        if (
            origin.model is not self._model
            or type(origin.row_ordinal) is not int
            or origin.row_ordinal != len(self._rows) + 1
            or origin.row_ordinal > self._model.manifest.row_count
            or type(origin.record_id) is not int
            or origin.record_id <= self._last_record_id
        ):
            raise MigrationFoundationError(
                "Company logical origins are incomplete or reordered"
            )
        visible = tuple(visible_contexts)
        remaining = set(visible)
        if not remaining or len(remaining) != len(visible):
            raise MigrationFoundationError(
                "Company source visibility is incomplete or duplicated"
            )
        checked: dict[str, CompanyContextIdentityDecision] = {}
        for decision in decisions:
            if (
                decision.context_hash not in remaining
                or decision.status is CompanyContextIdentityStatus.UNAVAILABLE
            ):
                raise MigrationFoundationError(
                    "Company context identity decision does not match observed visibility"
                )
            checked[decision.context_hash] = decision
            remaining.remove(decision.context_hash)
        if remaining:
            raise MigrationFoundationError(
                "Company context identity decisions are incomplete"
            )
        row = CompanyLogicalIdentityDecision(
            origin, tuple(checked[key] for key in visible)
        )
        self._rows.append(row)
        self._last_record_id = origin.record_id
        for decision in row.decisions:
            self._context_counts[decision.context_hash] += 1
            identifier = decision.destination_record_id
            if identifier is None:
                continue
            first = self._first_target_origin.setdefault(identifier, origin.row_ordinal)
            if first != origin.row_ordinal:
                self._collapsed_origins.update((first, origin.row_ordinal))

    def finish(self) -> tuple[CompanyLogicalIdentityDecision, ...]:
        """Return complete reconciled candidates after checking model coverage."""
        if self._finished is not None:
            return self._finished
        manifest = self._model.manifest
        expected = (
            manifest.context_row_counts
            if len(manifest.context_hashes) == 1
            else manifest.context_row_counts[1:]
        )
        if (
            len(self._rows) != manifest.row_count
            or tuple(self._context_counts.values()) != expected
        ):
            raise MigrationFoundationError(
                "Company logical identity reconciliation is incomplete"
            )
        self._finished = tuple(
            replace(row, collapsed=True)
            if row.origin.row_ordinal in self._collapsed_origins
            else row
            for row in self._rows
        )
        self._rows.clear()
        self._first_target_origin.clear()
        self._collapsed_origins.clear()
        return self._finished
