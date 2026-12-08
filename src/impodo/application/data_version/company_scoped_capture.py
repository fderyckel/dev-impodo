"""Capture and verify a bounded model population across an exact company choice."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from impodo.application.data_version.odoo_company_scope import (
    DataVersionOdooCompanyScopeService,
    OdooCompanyCaptureAdmission,
)
from impodo.application.odoo_source_capture_service import OdooSourceCaptureSession
from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.odoo.company_scoped_capture import (
    CompanyContextDigest,
    CompanyRelationshipValues,
    CompanyScalarValues,
    OdooCapturedCompanyRecord,
    OdooCompanyCaptureProbe,
    OdooCompanyCaptureSelection,
    OdooCompanyContextProof,
    OdooCompanyModelSpec,
    OdooCompanyObservation,
    OdooCompanyScopedCapture,
    OdooCompanyScopedCapturePlan,
    company_capture_contexts,
)
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_capture import MAX_ODOO_CAPTURE_ROOT_DATASETS
from impodo.domain.odoo_database_binding import OdooDatabaseBinding
from impodo.domain.odoo_source_capture import (
    CancellationProbe,
    CaptureScalar,
    OdooCapturePage,
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureConsistencyError,
    OdooSourceCaptureLimitError,
    OdooSourceCaptureRequest,
    require_not_cancelled,
)
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.shared.access import Actor
from impodo.domain.shared.models import ProtectedOdooReadContext


class CompanyScopedCaptureGateway(Protocol):
    """Closed model-specific verification and shared bounded page reads."""

    def recheck_scope(
        self,
        scope: OdooSourceCompanyScope,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> None: ...

    def probe_context(
        self,
        scope: OdooSourceCompanyScope,
        selection: OdooCompanyCaptureSelection,
        context: ProtectedOdooReadContext,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> OdooCompanyCaptureProbe: ...

    def count_matching(
        self,
        request: OdooSourceCaptureRequest,
        context: ProtectedOdooReadContext,
        *,
        limit: int,
        cancellation: CancellationProbe | None = None,
    ) -> int: ...

    def open_capture(
        self,
        request: OdooSourceCaptureRequest,
        context: ProtectedOdooReadContext,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> OdooSourceCaptureSession: ...


class CompanyScopedCaptureService:
    """Return a protected candidate only after all scoped values and facts agree."""

    def __init__(self, scopes: DataVersionOdooCompanyScopeService) -> None:
        self._scopes = scopes

    def prepare(
        self,
        binding: OdooDatabaseBinding,
        gateway: CompanyScopedCaptureGateway,
        *,
        selection: OdooCompanyCaptureSelection,
        expected_package_revision: int,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> OdooCompanyScopedCapturePlan:
        """Qualify one model through the shared model-set admission."""
        return self.prepare_many(
            binding, gateway, selections=(selection,),
            expected_package_revision=expected_package_revision, actor=actor,
            cancellation=cancellation,
        )[0]

    def prepare_many(
        self,
        binding: OdooDatabaseBinding,
        gateway: CompanyScopedCaptureGateway,
        *,
        selections: tuple[OdooCompanyCaptureSelection, ...] | None,
        expected_package_revision: int,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
        source_authority_hash: str | None = None,
        expected_reviewed_selection_hash: str | None = None,
    ) -> tuple[OdooCompanyScopedCapturePlan, ...]:
        """Qualify a bounded distinct model set under one exact scope review."""
        if selections is not None and (
            not selections
            or len(selections) > MAX_ODOO_CAPTURE_ROOT_DATASETS
            or len({selection.model for selection in selections}) != len(selections)
        ):
            raise OdooSourceCaptureConfigurationError("Choose a bounded set of distinct company capture models.")
        require_not_cancelled(cancellation)
        admission = self._scopes.admit_capture(
            binding, expected_package_revision=expected_package_revision, actor=actor,
        )
        scope = admission.scope
        if scope.authoring is not None:
            scope.authoring.require_authority(source_authority_hash)
            if (
                selections is not None
                or expected_reviewed_selection_hash != scope.authoring.selection_set_hash
            ):
                raise OdooSourceCaptureConfigurationError("Review the exact saved company model set before preparing it.")
            selections = tuple(OdooCompanyCaptureSelection(
                model=item.model,
                field_names=tuple(field.name for field in item.projection),
                relationship_names=tuple(field.name for field in item.relationship_projection),
            ) for item in scope.authoring.models)
        elif selections is None or expected_reviewed_selection_hash is not None:
            raise OdooSourceCaptureConfigurationError("Save the exact reviewed source company choices first.")
        gateway.recheck_scope(scope, cancellation=cancellation)
        plans = []
        for selection in selections:
            require_not_cancelled(cancellation)
            spec, proofs, _ = _probe_contexts(gateway, scope, selection, cancellation)
            plan = OdooCompanyScopedCapturePlan(
                scope.data_version_id,
                scope.content_hash,
                admission.package_revision,
                scope.choice.selected.odoo_major,
                selection,
                spec,
                proofs,
            )
            plan.require_scope(scope)
            plans.append(plan)
        gateway.recheck_scope(scope, cancellation=cancellation)
        self._scopes.assert_capture_current(binding, admission, actor=actor)
        require_not_cancelled(cancellation)
        return tuple(plans)

    def capture(
        self,
        binding: OdooDatabaseBinding,
        gateway: CompanyScopedCaptureGateway,
        plan: OdooCompanyScopedCapturePlan,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
        admission: OdooCompanyCaptureAdmission | None = None,
        source_authority_hash: str | None = None,
    ) -> OdooCompanyScopedCapture:
        """Count first, capture once per context, and independently re-read all facts."""
        require_not_cancelled(cancellation)
        admission = self._admit_plan(binding, plan, actor, admission)
        scope = admission.scope
        if scope.authoring is not None:
            scope.authoring.require_authority(source_authority_hash)
        plan.require_scope(scope)
        gateway.recheck_scope(scope, cancellation=cancellation)
        schema = _require_proofs(gateway, scope, plan, cancellation)
        contexts = company_capture_contexts(scope)
        requests = plan.requests(scope)
        policy = odoo_source_policy(plan.odoo_major)
        if policy is None:
            raise OdooSourceCaptureConsistencyError(
                "The Company source policy changed."
            )
        counts = _count_contexts(
            gateway, requests, contexts, policy.max_rows, cancellation
        )
        budget = _CaptureBudget(policy.max_snapshot_bytes)
        collector = _RecordCollector(scope, plan.spec)
        receipts = tuple(
            _read_context(
                gateway,
                request,
                context,
                count,
                budget,
                digest_fields=plan.spec.digest_fields(context),
                consume=collector.consumer(index, context),
                cancellation=cancellation,
            )
            for index, (request, context, count) in enumerate(
                zip(requests, contexts, counts, strict=True)
            )
        )
        records = collector.finish()
        # Re-read values as well as origins: company-dependent code may change
        # even while the physical record remains visible and has the same ID.
        for request, context, count, expected in zip(
            requests, contexts, counts, receipts, strict=True
        ):
            actual = _read_context(
                gateway,
                request,
                context,
                count,
                budget,
                digest_fields=plan.spec.digest_fields(context),
                consume=None,
                cancellation=cancellation,
            )
            if actual != expected:
                raise OdooSourceCaptureConsistencyError(
                    "Company changed during capture. Check the source again."
                )
        if _require_proofs(gateway, scope, plan, cancellation) != schema:
            raise OdooSourceCaptureConsistencyError(
                "Company field metadata changed during capture."
            )
        gateway.recheck_scope(scope, cancellation=cancellation)
        self._scopes.assert_capture_current(binding, admission, actor=actor)
        require_not_cancelled(cancellation)
        return OdooCompanyScopedCapture(
            plan.spec.model,
            plan.content_hash,
            scope.content_hash,
            plan.spec.membership_field,
            records,
            counts,
            tuple(receipt.digest for receipt in receipts),
            tuple(receipt.high_water_id for receipt in receipts),
            budget.response_bytes,
            budget.normalized_bytes,
            schema,
        )


    def recheck_receipts(
        self,
        binding: OdooDatabaseBinding,
        gateway: CompanyScopedCaptureGateway,
        plan: OdooCompanyScopedCapturePlan,
        *,
        expected_counts: tuple[int, ...],
        expected_digests: tuple[str, ...],
        expected_high_water_ids: tuple[int, ...],
        actor: Actor,
        cancellation: CancellationProbe | None = None,
        admission: OdooCompanyCaptureAdmission | None = None,
        source_authority_hash: str | None = None,
    ) -> None:
        """Recheck a candidate after other models have been read, without retaining rows."""
        require_not_cancelled(cancellation)
        admission = self._admit_plan(binding, plan, actor, admission)
        scope = admission.scope
        if scope.authoring is not None:
            scope.authoring.require_authority(source_authority_hash)
        plan.require_scope(scope)
        gateway.recheck_scope(scope, cancellation=cancellation)
        _require_proofs(gateway, scope, plan, cancellation)
        contexts = company_capture_contexts(scope)
        requests = plan.requests(scope)
        policy = odoo_source_policy(plan.odoo_major)
        if policy is None:
            raise OdooSourceCaptureConsistencyError("The company source policy changed.")
        counts = _count_contexts(gateway, requests, contexts, policy.max_rows, cancellation)
        if counts != expected_counts:
            raise OdooSourceCaptureConsistencyError("Company records changed during capture.")
        budget = _CaptureBudget(policy.max_snapshot_bytes)
        for request, context, count, digest, high_water in zip(
            requests, contexts, counts, expected_digests, expected_high_water_ids, strict=True,
        ):
            receipt = _read_context(
                gateway,
                request,
                context,
                count,
                budget,
                digest_fields=plan.spec.digest_fields(context),
                consume=None,
                cancellation=cancellation,
            )
            if receipt != _ContextReceipt(digest, high_water):
                raise OdooSourceCaptureConsistencyError("Company changed during capture. Check the source again.")
        _require_proofs(gateway, scope, plan, cancellation)
        gateway.recheck_scope(scope, cancellation=cancellation)
        self._scopes.assert_capture_current(binding, admission, actor=actor)
        require_not_cancelled(cancellation)


    def _admit_plan(self, binding: OdooDatabaseBinding, plan: OdooCompanyScopedCapturePlan,
                    actor: Actor, admission: OdooCompanyCaptureAdmission | None) -> OdooCompanyCaptureAdmission:
        if admission is None:
            return self._scopes.admit_capture(binding, expected_package_revision=plan.package_revision, actor=actor)
        if admission.package_revision != plan.package_revision:
            raise OdooSourceCaptureConsistencyError("Company capture plan revision changed")
        self._scopes.assert_capture_current(binding, admission, actor=actor)
        return admission


def _probe_contexts(
    gateway: CompanyScopedCaptureGateway,
    scope: OdooSourceCompanyScope,
    selection: OdooCompanyCaptureSelection,
    cancellation: CancellationProbe | None,
) -> tuple[
    OdooCompanyModelSpec,
    tuple[OdooCompanyContextProof, ...],
    CompanyCaptureModelSchema,
]:
    # The full model schema can be wider than the selected record fields. Keep
    # just the first verified copy and compact identity proofs for all contexts.
    first: OdooCompanyCaptureProbe | None = None
    proofs: list[OdooCompanyContextProof] = []
    for context in company_capture_contexts(scope):
        require_not_cancelled(cancellation)
        current = gateway.probe_context(
            scope, selection, context, cancellation=cancellation
        )
        if first is None:
            first = current
        elif current.spec != first.spec or current.schema != first.schema:
            raise OdooSourceCaptureConsistencyError(
                "The model field metadata differs across companies."
            )
        proofs.append(current.proof)
    if first is None:
        raise OdooSourceCaptureConsistencyError("Company model metadata is unavailable.")
    return first.spec, tuple(proofs), first.schema


def _require_proofs(
    gateway: CompanyScopedCaptureGateway,
    scope: OdooSourceCompanyScope,
    plan: OdooCompanyScopedCapturePlan,
    cancellation: CancellationProbe | None,
) -> CompanyCaptureModelSchema:
    spec, proofs, schema = _probe_contexts(gateway, scope, plan.selection, cancellation)
    if spec != plan.spec or proofs != plan.contexts:
        raise OdooSourceCaptureConsistencyError(
            "Company field metadata or read access changed."
        )
    return schema


def _count_contexts(
    gateway: CompanyScopedCaptureGateway,
    requests: tuple[OdooSourceCaptureRequest, ...],
    contexts: tuple[ProtectedOdooReadContext, ...],
    cap: int,
    cancellation: CancellationProbe | None,
) -> tuple[int, ...]:
    remaining = cap
    counts: list[int] = []
    for request, context in zip(requests, contexts, strict=True):
        require_not_cancelled(cancellation)
        count = gateway.count_matching(
            request,
            context,
            limit=remaining + 1,
            cancellation=cancellation,
        )
        if type(count) is not int or not 0 <= count <= remaining:
            raise OdooSourceCaptureLimitError(
                "Company across the chosen companies exceed the capture limit. Choose fewer companies."
            )
        remaining -= count
        counts.append(count)
    return tuple(counts)


@dataclass(slots=True)
class _CaptureBudget:
    maximum: int
    response_bytes: int = 0
    normalized_bytes: int = 0

    def add(self, response: int, normalized: int) -> None:
        self.response_bytes += response
        self.normalized_bytes += normalized
        if max(self.response_bytes, self.normalized_bytes) > self.maximum:
            raise OdooSourceCaptureLimitError(
                "Company capture exceeds the shared company byte limit."
            )


@dataclass(frozen=True, slots=True, repr=False)
class _RecordRow:
    identifier: int
    write_date: datetime | None
    values: CompanyScalarValues
    relationships: CompanyRelationshipValues


def _rows(
    page: OdooCapturePage, request: OdooSourceCaptureRequest
) -> Iterator[_RecordRow]:
    if tuple((item.field_name, item.field_type) for item in page.columns) != tuple(
        (item.name, item.field_type) for item in request.projection
    ) or tuple(
        (item.field_name, item.kind, item.relation_model) for item in page.relationships
    ) != tuple(
        (item.name, item.kind, item.relation_model)
        for item in request.relationship_projection
    ):
        raise OdooSourceCaptureConsistencyError("The model capture projection changed.")
    for index, identifier in enumerate(page.odoo_ids):
        yield _RecordRow(
            identifier,
            page.write_dates[index],
            tuple((column.field_name, column.values[index]) for column in page.columns),
            tuple(
                (column.field_name, column.values[index])
                for column in page.relationships
            ),
        )


@dataclass(frozen=True, slots=True)
class _ContextReceipt:
    digest: str
    high_water_id: int


def _read_context(
    gateway: CompanyScopedCaptureGateway,
    request: OdooSourceCaptureRequest,
    context: ProtectedOdooReadContext,
    count: int,
    budget: _CaptureBudget,
    *,
    digest_fields: tuple[str, ...],
    consume: Callable[[_RecordRow], None] | None,
    cancellation: CancellationProbe | None,
) -> _ContextReceipt:
    require_not_cancelled(cancellation)
    session = gateway.open_capture(request, context, cancellation=cancellation)
    if session.matching_rows != count:
        raise OdooSourceCaptureConsistencyError("Company count changed during capture.")
    digest = CompanyContextDigest()
    retained_fields = frozenset(digest_fields)
    seen = last = page_bytes = normalized = 0
    for page in session.pages():
        require_not_cancelled(cancellation)
        if page.first_row_ordinal != seen + 1 or seen + page.row_count > count:
            raise OdooSourceCaptureConsistencyError(
                "Company capture rows are incomplete."
            )
        budget.add(page.response_bytes, page.normalized_bytes)
        page_bytes += page.response_bytes
        normalized += page.normalized_bytes
        for row in _rows(page, request):
            if row.identifier <= last:
                raise OdooSourceCaptureConsistencyError(
                    "Company capture identities are duplicated or reordered."
                )
            last = row.identifier
            seen += 1
            digest.add(
                row.identifier,
                row.write_date,
                tuple(
                    (name, value)
                    for name, value in row.values
                    if name in retained_fields
                ),
                row.relationships,
            )
            if consume is not None:
                consume(row)
    accounting = session.accounting
    if (
        seen != count
        or accounting.row_count != count
        or accounting.high_water_id != last
        or accounting.normalized_bytes != normalized
        or accounting.response_bytes < page_bytes
    ):
        raise OdooSourceCaptureConsistencyError("Company capture accounting changed.")
    budget.add(accounting.response_bytes - page_bytes, 0)
    return _ContextReceipt(digest.hexdigest(), last)


@dataclass(slots=True)
class _Record:
    row: _RecordRow
    observations: dict[int, OdooCompanyObservation] = field(default_factory=dict)
    root_values: dict[tuple[str, int], CaptureScalar] = field(default_factory=dict)


class _RecordCollector:
    """Deduplicate within one selected model while preserving scoped observations."""

    def __init__(
        self, scope: OdooSourceCompanyScope, spec: OdooCompanyModelSpec
    ) -> None:
        selected = scope.choice.selected
        self._selected = selected.context.allowed_company_ids
        self._roots = {
            entry.company.company_id: entry.root_company_id
            for entry in selected.companies
        }
        self._shared = frozenset(spec.shared_fields)
        self._scoped = tuple(rule.projection.name for rule in spec.scoped_fields)
        self._root_fields = frozenset(
            rule.projection.name
            for rule in spec.scoped_fields
            if rule.scope is OdooCompanyValueScope.ROOT_COMPANY
        )
        self._membership = spec.membership_field
        self._records: dict[int, _Record] = {}

    def consumer(
        self, index: int, context: ProtectedOdooReadContext
    ) -> Callable[[_RecordRow], None]:
        def consume(row: _RecordRow) -> None:
            if index == 0:
                if row.identifier in self._records:
                    raise OdooSourceCaptureConsistencyError(
                        "The model capture has duplicate origins."
                    )
                self._records[row.identifier] = _Record(row)
            if len(context.allowed_company_ids) == 1:
                self._observe(row, context.primary_company_id)

        return consume

    def _shared_values(self, row: _RecordRow) -> CompanyScalarValues:
        return tuple(
            (name, value) for name, value in row.values if name in self._shared
        )

    def _members(self, row: _RecordRow) -> tuple[int, ...] | None:
        if self._membership is None:
            return None
        return dict(row.relationships)[self._membership]

    def _observe(self, row: _RecordRow, company: int) -> None:
        record = self._records.get(row.identifier)
        if record is None:
            raise OdooSourceCaptureConsistencyError(
                "A record is missing from the broad company read."
            )
        base = record.row
        if (
            base.write_date != row.write_date
            or self._shared_values(base) != self._shared_values(row)
            or company in record.observations
        ):
            raise OdooSourceCaptureConsistencyError(
                "Shared values changed between company contexts."
            )
        broad_members, current_members = self._members(base), self._members(row)
        if (
            broad_members is not None
            and current_members is not None
            and (
                not set(current_members).issubset(broad_members)
                or (company in broad_members) != (company in current_members)
            )
        ):
            raise OdooSourceCaptureConsistencyError(
                "Company membership changed between contexts."
            )
        values = dict(row.values)
        for name in self._root_fields:
            key = (name, self._roots[company])
            value = values[name]
            if key in record.root_values and record.root_values[key] != value:
                raise OdooSourceCaptureConsistencyError(
                    "A scoped value differs within the same root company."
                )
            record.root_values[key] = value
        record.observations[company] = OdooCompanyObservation(
            company,
            tuple((name, values[name]) for name in self._scoped),
            row.relationships,
        )

    def finish(self) -> tuple[OdooCapturedCompanyRecord, ...]:
        records: list[OdooCapturedCompanyRecord] = []
        for identifier, record in sorted(self._records.items()):
            row = record.row
            members = self._members(row)
            if not record.observations or (
                members is not None
                and not set(members)
                .intersection(self._selected)
                .issubset(record.observations)
            ):
                raise OdooSourceCaptureConsistencyError(
                    "Company visibility is incomplete."
                )
            records.append(
                OdooCapturedCompanyRecord(
                    identifier,
                    row.write_date,
                    self._shared_values(row),
                    row.relationships,
                    tuple(
                        record.observations[company]
                        for company in self._selected
                        if company in record.observations
                    ),
                )
            )
        return tuple(records)
