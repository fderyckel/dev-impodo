"""Internal group views of authenticated company-capture records.

These views carry protected origin and relationship facts alongside the scalar
rows consumed by shared preparation. They do not confer matching or execution
authority and must not be published as ordinary source datasets.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType

from impodo.domain.odoo.company import odoo_company_context_hash
from impodo.domain.odoo.company_capture_manifest import OdooCompanyCaptureManifest
from impodo.domain.odoo.company_scoped_capture import (
    CompanyRelationshipValues,
    CompanyScalarValues,
    OdooCapturedCompanyRecord,
    OdooCompanyObservation,
    company_capture_contexts,
)
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_capture import (
    odoo_capture_candidate_type,
    odoo_column_stable_key,
)
from impodo.domain.preparation.source import SourceRow
from impodo.domain.project.foundation import MigrationFoundationError, require_hash
from impodo.domain.workspace.contracts import SourceDatasetColumn


@dataclass(frozen=True, slots=True, repr=False)
class CompanyProjectionContext:
    """One selected singleton and its verified root, even if not selected itself."""

    scope_hash: str
    context_hash: str
    company_id: int
    root_company_id: int
    ordinal: int


@dataclass(frozen=True, slots=True, repr=False)
class CompanyProjectionModel:
    """Bind one model to the accepted package, receipt and exact source scope.

    Construct once per verified manifest, not once per logical row. The caller
    must obtain the hashes from the accepted package and its receipt and verify
    all retained observations before using any projected candidate.
    """

    manifest: OdooCompanyCaptureManifest
    scope: OdooSourceCompanyScope
    source_package_hash: str
    acceptance_request_hash: str
    contexts: tuple[CompanyProjectionContext, ...] = field(init=False)
    columns: tuple[SourceDatasetColumn, ...] = field(init=False)
    _contexts_by_hash: Mapping[str, CompanyProjectionContext] = field(
        init=False, compare=False
    )
    _contexts_by_company: Mapping[int, CompanyProjectionContext] = field(
        init=False, compare=False
    )

    def __post_init__(self) -> None:
        require_hash(self.source_package_hash, "source_package_hash")
        require_hash(self.acceptance_request_hash, "acceptance_request_hash")
        manifest = self.manifest
        scope = self.scope
        capture_context_hashes = tuple(
            odoo_company_context_hash(
                context.primary_company_id, context.allowed_company_ids
            )
            for context in company_capture_contexts(scope)
        )
        selected = scope.choice.selected
        if (
            manifest.project_id != scope.project_id
            or manifest.data_version_id != scope.data_version_id
            or manifest.scope_hash != scope.content_hash
            or manifest.odoo_major != selected.odoo_major
            or manifest.context_hashes != capture_context_hashes
        ):
            raise MigrationFoundationError(
                "Company projection does not match the captured source scope"
            )
        roots = {
            entry.company.company_id: entry.root_company_id
            for entry in selected.companies
        }
        contexts = tuple(
            CompanyProjectionContext(
                scope_hash=manifest.scope_hash,
                context_hash=odoo_company_context_hash(company_id, (company_id,)),
                company_id=company_id,
                root_company_id=roots[company_id],
                ordinal=ordinal,
            )
            for ordinal, company_id in enumerate(selected.context.allowed_company_ids)
        )
        object.__setattr__(self, "contexts", contexts)
        object.__setattr__(
            self,
            "_contexts_by_hash",
            MappingProxyType({context.context_hash: context for context in contexts}),
        )
        object.__setattr__(
            self,
            "_contexts_by_company",
            MappingProxyType({context.company_id: context for context in contexts}),
        )
        object.__setattr__(
            self,
            "columns",
            tuple(
                SourceDatasetColumn(
                    ordinal,
                    name,
                    odoo_column_stable_key(manifest.model, name),
                    odoo_capture_candidate_type(field_type),
                )
                for ordinal, (name, field_type, _) in enumerate(
                    manifest.scalar_rules, 1
                )
            ),
        )

    def selected_context(self, context_hash: str) -> CompanyProjectionContext:
        """Resolve a singleton in this exact accepted selection, never a broad read."""
        context = self._contexts_by_hash.get(context_hash)
        if context is None:
            raise MigrationFoundationError(
                "Company context is not in the accepted selection"
            )
        return context


@dataclass(frozen=True, slots=True, repr=False)
class CompanyRecordOrigin:
    """Protected physical origin, independent of a context-local row position."""

    model: CompanyProjectionModel
    row_ordinal: int
    record_id: int
    write_date: datetime | None


@dataclass(frozen=True, slots=True, repr=False)
class CompanyContextRecord:
    """A visible logical record in one context with separate relationship evidence."""

    origin: CompanyRecordOrigin
    context: CompanyProjectionContext
    shared_values: CompanyScalarValues
    observation: OdooCompanyObservation

    @property
    def model(self) -> CompanyProjectionModel:
        """Return the exact model binding retained by the physical origin."""
        return self.origin.model

    @property
    def relationships(self) -> CompanyRelationshipValues:
        """Retain protected references exactly as observed in this context."""
        return self.observation.relationships

    def to_source_row(self, context_row_ordinal: int) -> SourceRow:
        """Build a fresh, scalar-only shared preparation row in reviewed order.

        Its position is local to the visible context's sequence. Original row
        position and Odoo identifiers stay in protected origin evidence.
        """
        if type(context_row_ordinal) is not int or context_row_ordinal < 1:
            raise MigrationFoundationError("Company context row position is invalid")
        values = dict(self.shared_values)
        values.update(self.observation.values)
        return SourceRow(
            context_row_ordinal,
            {
                column.source_name: values[column.source_name]
                for column in self.model.columns
            },
        )


@dataclass(frozen=True, slots=True, repr=False)
class CompanyLogicalRecord:
    """One unique model record with immutable shared values and visible observations.

    The accepted-evidence verifier supplies the already reconciled typed
    capture record in its original broad order. This wrapper never fabricates
    observations from direct membership or supplies blanks for invisible rows.
    """

    model: CompanyProjectionModel
    row_ordinal: int
    captured: OdooCapturedCompanyRecord
    origin: CompanyRecordOrigin = field(init=False)

    def __post_init__(self) -> None:
        if (
            type(self.row_ordinal) is not int
            or not 1 <= self.row_ordinal <= self.model.manifest.row_count
        ):
            raise MigrationFoundationError("Company logical row position is invalid")
        object.__setattr__(
            self,
            "origin",
            CompanyRecordOrigin(
                self.model,
                self.row_ordinal,
                self.captured.record_id,
                self.captured.write_date,
            ),
        )

    @property
    def shared_values(self) -> CompanyScalarValues:
        """Return shared business values; an all-scoped model has none."""
        return self.captured.shared_values

    @property
    def broad_relationships(self) -> CompanyRelationshipValues:
        """Retain protected relationships as observed in the broad source read."""
        return self.captured.broad_relationships

    @property
    def direct_membership(self) -> tuple[int, ...] | None:
        """Return observed broad assignment, not visibility or global membership.

        None means there is no declared membership field. Empty means that
        the declared relationship was observed blank.
        """
        name = self.model.manifest.membership_field
        return dict(self.broad_relationships)[name] if name is not None else None

    @property
    def visible_contexts(self) -> tuple[str, ...]:
        """Return exactly the visible selected context hashes in capture order."""
        return tuple(
            self.model._contexts_by_company[observation.company_id].context_hash
            for observation in self.captured.observations
        )

    def visible_records(self) -> Iterator[CompanyContextRecord]:
        """Visit only observed contexts once, in the verified selected order."""
        for observation in self.captured.observations:
            yield CompanyContextRecord(
                self.origin,
                self.model._contexts_by_company[observation.company_id],
                self.shared_values,
                observation,
            )

    def context_record(self, context_hash: str) -> CompanyContextRecord | None:
        """Project an observed selected context, or explicit unavailability.

        A visible field with a None scalar remains an observed blank inside
        the returned record. A selected but unseen context returns no record.
        """
        context = self.model.selected_context(context_hash)
        observations = self.captured.observations
        # The capture verifier established this exact selected-context order.
        # Binary search avoids rescanning every observation for each context.
        index = bisect_left(
            observations,
            context.ordinal,
            key=lambda item: self.model._contexts_by_company[item.company_id].ordinal,
        )
        if (
            index == len(observations)
            or observations[index].company_id != context.company_id
        ):
            return None
        return CompanyContextRecord(
            self.origin, context, self.shared_values, observations[index]
        )
