"""Count adjacent authenticated company captures without retaining business rows."""

from __future__ import annotations

from dataclasses import dataclass

from impodo.application.data_version.company_source_projection import (
    CompanySourceProjection,
)
from impodo.domain.odoo.company_scoped_capture import CompanyScalarValues
from impodo.domain.odoo.company_source_projection import CompanyLogicalRecord
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationConflictError, require_revision
from impodo.domain.serialization import content_hash
from impodo.domain.source_snapshot import EncodedSourceCell


@dataclass(frozen=True, slots=True)
class CompanySavedChangeCounts:
    """Counts within one logical population, or one selected visible context."""

    added: int
    changed: int
    removed: int
    unchanged: int

    @property
    def previous_count(self) -> int:
        return self.removed + self.changed + self.unchanged

    @property
    def current_count(self) -> int:
        return self.added + self.changed + self.unchanged


@dataclass(frozen=True, slots=True)
class CompanySavedContextChanges:
    """A position in the reviewed company selection; never a raw company ID."""

    ordinal: int
    counts: CompanySavedChangeCounts


@dataclass(frozen=True, slots=True)
class CompanySavedModelChanges:
    """One logical change total plus separate overlapping context populations."""

    model: str
    logical: CompanySavedChangeCounts
    contexts: tuple[CompanySavedContextChanges, ...]


@dataclass(frozen=True, slots=True)
class CompanySavedVersionComparison:
    """Value-free comparison of two exact retained versions, not write authority."""

    previous: int
    current: int
    models: tuple[CompanySavedModelChanges, ...] = ()
    unavailable: str | None = None

    def __post_init__(self) -> None:
        require_revision(self.current, "current_version")
        if self.previous != self.current - 1 or bool(self.models) == bool(
            self.unavailable
        ):
            raise MigrationConflictError("Company saved comparison is incomplete")


@dataclass(frozen=True, slots=True, repr=False)
class _RecordFingerprint:
    logical: str
    contexts: tuple[tuple[int, str], ...]


def _typed_values(
    values: CompanyScalarValues,
) -> tuple[tuple[str, int, str | None], ...]:
    # Reuse the protected scalar snapshot encoding, distinguishing null,
    # false, zero, and textual representations. Do not hash volatile write
    # dates, whose changes alone do not change reviewed business values.
    return tuple(
        (name, int(cell.kind), cell.text)
        for name, value in values
        for cell in (EncodedSourceCell.from_python(value),)
    )


def _fingerprint(record: CompanyLogicalRecord) -> _RecordFingerprint:
    shared = content_hash(_typed_values(record.shared_values))
    contexts = tuple(
        (
            context.context.ordinal + 1,
            content_hash(
                (
                    shared,
                    _typed_values(context.observation.values),
                    context.relationships,
                )
            ),
        )
        for context in record.visible_records()
    )
    return _RecordFingerprint(
        content_hash((shared, record.broad_relationships, contexts)),
        contexts,
    )


@dataclass(slots=True)
class _Counter:
    added: int = 0
    changed: int = 0
    removed: int = 0
    unchanged: int = 0

    def record(self, previous: str | None, current: str | None) -> None:
        if previous is None:
            if current is None:
                raise MigrationConflictError("Company comparison record is missing")
            self.added += 1
        elif current is None:
            self.removed += 1
        elif previous == current:
            self.unchanged += 1
        else:
            self.changed += 1

    def finish(self, previous: int, current: int) -> CompanySavedChangeCounts:
        counts = CompanySavedChangeCounts(
            self.added, self.changed, self.removed, self.unchanged
        )
        if (counts.previous_count, counts.current_count) != (previous, current):
            raise MigrationConflictError(
                "Company saved comparison counts are incomplete"
            )
        return counts


class _ModelChanges:
    def __init__(self) -> None:
        self.logical = _Counter()
        self.contexts: dict[int, _Counter] = {}

    def record(
        self, previous: _RecordFingerprint | None, current: _RecordFingerprint | None
    ) -> None:
        self.logical.record(
            previous.logical if previous else None, current.logical if current else None
        )
        old = dict(previous.contexts) if previous else {}
        new = dict(current.contexts) if current else {}
        for ordinal in old.keys() | new.keys():
            counter = self.contexts.setdefault(ordinal, _Counter())
            counter.record(old.get(ordinal), new.get(ordinal))


class CompanySavedComparisonAccumulator:
    """Hold only prior bounded digests and stream the newer authenticated scan.

    The shared capture policy bounds models and observations; no complete
    business-row matrix, database owner or record identifier leaves this
    disposable comparison. Its aggregate is valid only after both accepted
    projections have completed and their saved configuration was reverified.
    """

    def __init__(self) -> None:
        self._previous: dict[str, dict[int, _RecordFingerprint]] = {}
        self._changes: dict[str, _ModelChanges] = {}
        self._prior_scope: OdooSourceCompanyScope | None = None
        self._observed_new_models: set[str] = set()

    def retain_previous(self, record: CompanyLogicalRecord) -> None:
        """Retain one hash per prior logical origin and visible context."""
        model = record.model.manifest.model
        rows = self._previous.setdefault(model, {})
        identifier = record.origin.record_id
        if identifier in rows or len(rows) >= record.model.manifest.row_count:
            raise MigrationConflictError(
                "Company comparison contains duplicate origins"
            )
        rows[identifier] = _fingerprint(record)

    def bind_previous(self, projection: CompanySourceProjection) -> None:
        """Allow origin matching only after the previous complete scan passed."""
        self._prior_scope = projection.models[0].scope

    def compare_current(self, record: CompanyLogicalRecord) -> None:
        """Match the same-generation protected origin exactly once."""
        model = record.model.manifest.model
        if model not in self._observed_new_models:
            prior, scope = self._prior_scope, record.model.scope
            if (
                prior is None
                or prior.generation_hash != scope.generation_hash
                or prior.choice.database_scope_hash != scope.choice.database_scope_hash
                or prior.choice.selected.context != scope.choice.selected.context
                or prior.choice.selected.companies != scope.choice.selected.companies
            ):
                raise MigrationConflictError(
                    "Company saved captures do not share a source generation and scope"
                )
            self._observed_new_models.add(model)
        previous = self._previous.setdefault(model, {}).pop(
            record.origin.record_id, None
        )
        self._changes.setdefault(model, _ModelChanges()).record(
            previous, _fingerprint(record)
        )

    def finish(
        self,
        previous: CompanySourceProjection,
        current: CompanySourceProjection,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> tuple[CompanySavedModelChanges, ...]:
        """Validate full coverage including empty models and invisible contexts."""
        old_receipt, new_receipt = (
            previous.receipt.acceptance,
            current.receipt.acceptance,
        )
        if (
            old_receipt.generation_hash != new_receipt.generation_hash
            or old_receipt.database_scope_hash != new_receipt.database_scope_hash
            or old_receipt.organization_id != new_receipt.organization_id
        ):
            raise MigrationConflictError(
                "Company saved captures do not share a source generation"
            )
        old_models = _model_counts(previous)
        new_models = _model_counts(current)
        if (
            set(old_models) != set(new_models)
            or not (self._previous.keys() | self._changes.keys()) <= old_models.keys()
        ):
            raise MigrationConflictError("Company saved capture model coverage changed")
        results = []
        for model in sorted(old_models):
            require_not_cancelled(cancellation)
            old_count, old_contexts = old_models[model]
            new_count, new_contexts = new_models[model]
            if tuple(old_contexts) != tuple(new_contexts):
                raise MigrationConflictError(
                    "Company saved capture context order changed"
                )
            changes = self._changes.pop(model, _ModelChanges())
            for removed in self._previous.pop(model, {}).values():
                require_not_cancelled(cancellation)
                changes.record(removed, None)
            if not changes.contexts.keys() <= set(range(1, len(old_contexts) + 1)):
                raise MigrationConflictError(
                    "Company saved comparison observed an unknown context"
                )
            results.append(
                CompanySavedModelChanges(
                    model,
                    changes.logical.finish(old_count, new_count),
                    tuple(
                        CompanySavedContextChanges(
                            ordinal,
                            changes.contexts.get(ordinal, _Counter()).finish(
                                old_contexts[key],
                                new_contexts[key],
                            ),
                        )
                        for ordinal, key in enumerate(old_contexts, 1)
                    ),
                )
            )
        return tuple(results)


def _model_counts(
    projection: CompanySourceProjection,
) -> dict[str, tuple[int, dict[str, int]]]:
    receipts = {item.dataset_id: item for item in projection.receipt.models}
    return {
        model.manifest.model: (
            receipts[model.manifest.dataset_id].logical_row_count,
            dict(receipts[model.manifest.dataset_id].context_row_counts),
        )
        for model in projection.models
    }
