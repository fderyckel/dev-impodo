"""Bounded Stage 4 choice review over the durable group mapping selection.

Only opaque form tokens and option ordinals cross the browser boundary.
Unconfirmed discovery is transient; a confirmed mapping is reopened from the
authenticated selection receipt. Neither constitutes a group draft or approval.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from secrets import token_urlsafe
from threading import RLock
from time import monotonic
from uuid import uuid4

from impodo.application.data_version.company_destination_mapping_service import (
    CompanyDestinationDiscovery,
)
from impodo.application.data_version.company_mapping_selection_contracts import (
    CompanyMappingSelectionReceipt,
)
from impodo.application.data_version.company_mapping_selection_service import (
    CompanyMappingSelectionView,
)
from impodo.domain.odoo.company_mapping import OdooCompanyMappingPair
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.shared.access import Actor
from impodo.web.composition.company_destination_setup import CompanyDestinationStatus


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationReviewKey:
    """Bind private choices to one actor, authenticated browser session and Project."""

    actor: Actor
    session_token: str
    project_id: str
    workspace_id: str


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationReview:
    """One checked discovery and optional collectively reviewed mapping."""

    token: str
    expires_at: float
    discovery: CompanyDestinationDiscovery = field(repr=False)
    operation_id: str
    expected_revision: int | None
    selections: tuple[int | None, ...] = ()
    receipt: CompanyMappingSelectionReceipt | None = field(default=None, repr=False)

    def pairs(self, selected: tuple[int | None, ...]) -> tuple[OdooCompanyMappingPair, ...]:
        source = self.discovery.source_scope.choice.selected.companies
        destination = self.discovery.access.companies
        if len(selected) != len(source) or any(
            ordinal is None or not 1 <= ordinal <= len(destination) for ordinal in selected
        ) or len(set(selected)) != len(selected):
            raise MigrationConflictError("Map every selected source company to a distinct destination company.")
        return tuple(
            OdooCompanyMappingPair(entry.company.company_id, destination[ordinal - 1].company.company_id)
            for entry, ordinal in zip(source, selected, strict=True)
            if ordinal is not None
        )

    def current_for(self, status: CompanyDestinationStatus) -> bool:
        discovery = self.discovery
        return (
            status.ready_to_check_companies
            and status.acceptance_request_hash == discovery.acceptance_request_hash
            and status.data_version_revision == discovery.source_data_version_revision
            and status.source_scope == discovery.source_scope
            and status.destination_binding == discovery.destination_binding
            and status.workspace.revision == discovery.destination_workspace_revision
            and status.credential_status.binding_hash == discovery.credential_binding_hash
        )


class CompanyDestinationReviewStore:
    """Retain up to 32 choice packets for 15 minutes, scoped to one process."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._entries: dict[CompanyDestinationReviewKey, CompanyDestinationReview] = {}

    def remember(
        self, key: CompanyDestinationReviewKey, discovery: CompanyDestinationDiscovery,
        *, expected_revision: int | None = None,
    ) -> CompanyDestinationReview:
        self._require_owner(key, discovery)
        review = CompanyDestinationReview(
            token_urlsafe(32), monotonic() + 15 * 60, discovery,
            str(uuid4()), expected_revision,
        )
        return self._remember(key, review)

    @staticmethod
    def _require_owner(key: CompanyDestinationReviewKey, discovery: CompanyDestinationDiscovery) -> None:
        if discovery.source_workspace_id != key.workspace_id or discovery.source_scope.project_id != key.project_id:
            raise MigrationConflictError("The checked group destination belongs to another Project.")

    def remember_saved(
        self, key: CompanyDestinationReviewKey, saved: CompanyMappingSelectionView,
    ) -> CompanyDestinationReview:
        """Reconstruct display ordinals from authenticated company pairs on restart."""
        discovery = saved.discovery
        self._require_owner(key, discovery)
        destination = {item.company.company_id: ordinal for ordinal, item in enumerate(discovery.access.companies, 1)}
        pairs = {item.source_company_id: item.destination_company_id for item in saved.mapping.reviewed_mapping.pairs}
        try:
            selections = tuple(destination[pairs[item.company.company_id]] for item in discovery.source_scope.choice.selected.companies)
        except KeyError as error:
            raise MigrationConflictError("The saved company matches changed.") from error
        review = CompanyDestinationReview(
            token_urlsafe(32), monotonic() + 15 * 60, discovery,
            saved.receipt.request.operation_id, saved.receipt.request.expected_revision,
            selections, saved.receipt,
        )
        if tuple(sorted(review.pairs(selections))) != saved.mapping.reviewed_mapping.pairs:
            raise MigrationConflictError("The saved company matches changed.")
        return self._remember(key, review)

    def _remember(self, key: CompanyDestinationReviewKey, review: CompanyDestinationReview) -> CompanyDestinationReview:
        with self._lock:
            now = monotonic()
            self._entries = {item: entry for item, entry in self._entries.items() if entry.expires_at > now}
            self._entries.pop(key, None)
            if len(self._entries) >= 32:
                self._entries.pop(next(iter(self._entries)))
            self._entries[key] = review
        return review

    def current(self, key: CompanyDestinationReviewKey, status: CompanyDestinationStatus) -> CompanyDestinationReview | None:
        with self._lock:
            review = self._entries.get(key)
            if review is None:
                return None
            if review.expires_at <= monotonic() or not review.current_for(status):
                self._entries.pop(key, None)
                return None
            return review

    def require_submission(self, key: CompanyDestinationReviewKey, token: str) -> CompanyDestinationReview:
        """Resolve an opaque form token; the mapping service rechecks all authority."""
        with self._lock:
            review = self._entries.get(key)
            if review is None or review.expires_at <= monotonic() or review.token != token:
                raise MigrationConflictError("The company review changed or expired. Check destination companies again.")
            return review

    def record(
        self, key: CompanyDestinationReviewKey, review: CompanyDestinationReview,
        selected: tuple[int | None, ...], saved: CompanyMappingSelectionView | None,
    ) -> CompanyDestinationReview:
        """Keep a still-present review and its exact save receipt for a retry."""
        if saved is not None and (
            saved.mapping.source_scope != review.discovery.source_scope
            or saved.mapping.acceptance_request_hash != review.discovery.acceptance_request_hash
            or saved.mapping.destination_binding != review.discovery.destination_binding
            or saved.mapping.reviewed_mapping.pairs != tuple(sorted(review.pairs(selected)))
            or saved.receipt.request.operation_id != review.operation_id
            or saved.receipt.request.expected_revision != review.expected_revision
        ):
            raise MigrationConflictError("The checked company mapping changed.")
        if review.receipt is not None and saved is None:
            # A failed re-submit must not make a confirmed choice look editable.
            return review
        updated = replace(review, selections=selected, receipt=saved.receipt if saved else None)
        with self._lock:
            if self._entries.get(key) != review or review.expires_at <= monotonic():
                raise MigrationConflictError("The company review changed or expired. Check destination companies again.")
            self._entries[key] = updated
        return updated
