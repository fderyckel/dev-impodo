"""Authorize and orchestrate one closed live Odoo-source page stream."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from secrets import token_urlsafe
from threading import RLock
from time import monotonic
from typing import Protocol

from impodo.application.workspace.access import WorkspaceAccessService
from impodo.domain.odoo.compatibility import OdooOperation, assess_odoo_operation
from impodo.domain.odoo.contracts import MetadataSnapshot
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    relationship_expansion_suggestions,
    review_relationship_scope,
)
from impodo.domain.odoo_source_scope import propose_related_odoo_data
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.shared.models import (
    FieldMetadata,
    OdooReadIdentity,
    ProtectedOdooReadContext,
    same_odoo_selection_options,
)
from impodo.domain.workspace.contracts import (
    OdooSchemaCatalog,
    SchemaField,
    SchemaOrigin,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import (
    SourceMode,
    WorkspaceState,
    WorkspaceStatus,
)

from ..domain.odoo_capture import (
    MAX_APPROVED_DISCOVERY_OMISSIONS,
    OdooCaptureContractError,
    OdooCaptureRole,
    OdooCaptureSelection,
    OdooDiscoveryLink,
    odoo_capture_selection_set_hash,
    require_consistent_odoo_capture_selection_set,
)
from ..domain.odoo_provenance import OdooOriginBatch
from ..domain.odoo_source_capture import (
    CancellationProbe,
    OdooCaptureAccounting,
    OdooCaptureAssessment,
    OdooCapturePage,
    OdooCaptureSample,
    OdooSourceCaptureAccessRefreshRequired,
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureConsistencyError,
    OdooSourceCaptureLinkedRecordsUnavailable,
    OdooSourceCaptureRequest,
    OdooSourceCaptureRowLimitExceeded,
    plan_odoo_source_capture,
    require_not_cancelled,
)
from ..domain.odoo_source_policy import odoo_source_policy_from_hash
from .odoo_capture_filters import OdooCaptureFilterStore
from .odoo_dependency_capture import (
    ProtectedDependencyClosure,
    discover_dependency_closure,
    require_capture_matches_discovery,
)


class OdooCaptureWorkspaceReader(Protocol):
    def get(self, workspace_id: str) -> WorkspaceState: ...


class OdooCaptureSelectionReader(Protocol):
    def get_current_odoo_capture_selections(
        self,
        workspace_id: str,
    ) -> tuple[OdooCaptureSelection, ...]: ...


class OdooCaptureSchemaReader(Protocol):
    def get_odoo_schema_catalog(
        self,
        workspace_id: str,
    ) -> OdooSchemaCatalog | None: ...


class OdooCaptureRelationshipScopeReader(Protocol):
    def get_current_odoo_relationship_scope(
        self,
        workspace_id: str,
    ) -> OdooRelationshipScope | None: ...


class OdooSourceCaptureSession(Protocol):
    def pages(self) -> Iterable[OdooCapturePage]: ...

    @property
    def matching_rows(self) -> int: ...

    @property
    def accounting(self) -> OdooCaptureAccounting: ...


class OdooSourceCapturePort(Protocol):
    """Closed adapter surface; there is no raw domain/method/context call."""

    def probe_identity(
        self,
        request: OdooSourceCaptureRequest,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> tuple[OdooReadIdentity, ProtectedOdooReadContext]: ...

    def probe_schema(
        self,
        request: OdooSourceCaptureRequest,
        context: ProtectedOdooReadContext,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> MetadataSnapshot: ...

    def open_capture(
        self,
        request: OdooSourceCaptureRequest,
        context: ProtectedOdooReadContext,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> OdooSourceCaptureSession: ...

    def count_matching(
        self,
        request: OdooSourceCaptureRequest,
        context: ProtectedOdooReadContext,
        *,
        limit: int,
        cancellation: CancellationProbe | None = None,
    ) -> int: ...

    def scan_origins(
        self,
        request: OdooSourceCaptureRequest,
        context: ProtectedOdooReadContext,
        *,
        cancellation: CancellationProbe | None = None,
        observe_page: Callable[[int, int], None] | None = None,
    ) -> tuple[OdooOriginBatch, ...]: ...

    def sample(
        self,
        request: OdooSourceCaptureRequest,
        context: ProtectedOdooReadContext,
        *,
        limit: int,
        cancellation: CancellationProbe | None = None,
    ) -> OdooCaptureSample: ...


@dataclass(frozen=True, slots=True)
class OdooSourceCaptureResult:
    """Completed read accounting; Phase 4 owns artifact publication."""

    request: OdooSourceCaptureRequest
    selection: OdooCaptureSelection
    accounting: OdooCaptureAccounting
    matching_rows: int


@dataclass(frozen=True, slots=True)
class OdooCaptureSetAssessment:
    """Current model counts, or the single plan that exceeded its limit."""

    selection_hash: str
    items: tuple[tuple[OdooCaptureSelection, OdooCaptureAssessment], ...]

    @property
    def matching_rows(self) -> int:
        return sum(assessment.matching_rows for _, assessment in self.items)

    @property
    def maximum_rows(self) -> int:
        return sum(assessment.maximum_rows for _, assessment in self.items)

    @property
    def exceeds_maximum(self) -> bool:
        return any(assessment.exceeds_maximum for _, assessment in self.items)

    @property
    def batch_count(self) -> int | None:
        if self.exceeds_maximum:
            return None
        return sum((assessment.batch_count or 0) for _, assessment in self.items)

    @property
    def page_size(self) -> int:
        """Return the largest request size for compact legacy summaries."""

        return max(assessment.page_size for _, assessment in self.items)


@dataclass(frozen=True, slots=True)
class PreparedOdooCaptureAssessment:
    """Immutable local inputs for one remote-only set assessment."""

    workspace_id: str
    contexts: tuple[
        tuple[
            OdooSourceCaptureRequest,
            OdooSchemaCatalog,
            OdooCaptureSelection,
        ],
        ...,
    ]

    @property
    def schema(self) -> OdooSchemaCatalog:
        return self.contexts[0][1]

    @property
    def selections(self) -> tuple[OdooCaptureSelection, ...]:
        return tuple(selection for _, _, selection in self.contexts)


@dataclass(frozen=True, slots=True)
class _DiscoveryOmissionCandidate:
    workspace_id: str
    selection_hash: str
    actor: Actor
    expires_at: float
    links: tuple[OdooDiscoveryLink, ...] = dataclass_field(repr=False)


def _eligible_discovery_omissions(
    prepared: PreparedOdooCaptureAssessment, links: tuple[OdooDiscoveryLink, ...],
) -> bool:
    """Only optional inverse discovery edges can be omitted without changing value evidence."""
    requests = {request.model: request for request, _, _ in prepared.contexts}
    fields = {model.name: {field.name: field for field in model.fields} for model in prepared.schema.models}
    if not 1 <= len(links) <= MAX_APPROVED_DISCOVERY_OMISSIONS:
        return False
    for link in links:
        source = requests.get(link.source_model)
        target = requests.get(link.relation_model)
        schema_field = fields.get(link.source_model, {}).get(link.field_name)
        if (
            source is None or target is None or target.capture_role is not OdooCaptureRole.LINKED_ONLY
            or schema_field is None or schema_field.required or schema_field.type != "one2many"
            or not any(item.name == link.field_name and item.relation_model == link.relation_model
                       for item in source.discovery_relationship_projection)
        ):
            return False
    return True


class OdooSourceCaptureService:
    """Keep selection/schema/identity stable around one validated page stream."""

    def __init__(
        self,
        workspaces: OdooCaptureWorkspaceReader,
        selections: OdooCaptureSelectionReader,
        schemas: OdooCaptureSchemaReader,
        authorization: WorkspaceAccessService,
        capture_filters: OdooCaptureFilterStore | None = None,
        relationship_scopes: OdooCaptureRelationshipScopeReader | None = None,
    ) -> None:
        self._workspaces = workspaces
        self._selections = selections
        self._schemas = schemas
        self._authorization = authorization
        self._capture_filters = capture_filters
        self._relationship_scopes = relationship_scopes
        self._omission_candidates: dict[str, _DiscoveryOmissionCandidate] = {}
        self._omission_lock = RLock()

    def offer_discovery_omission(
        self, prepared: PreparedOdooCaptureAssessment, failure: OdooSourceCaptureLinkedRecordsUnavailable,
        *, actor: Actor,
    ) -> str | None:
        """Return a short-lived opaque approval token for a currently observed optional link."""
        self._authorization.require(actor, Capability.SOURCE_CAPTURE, workspace_id=prepared.workspace_id)
        links = failure.links
        if (
            self._capture_filters is None
            or not _eligible_discovery_omissions(prepared, links)
            or {link.member_id for link in links} != set(failure.missing_members)
        ):
            return None
        self.require_current_assessment(prepared)
        token = token_urlsafe(32)
        with self._omission_lock:
            now = monotonic()
            self._omission_candidates = {key: value for key, value in self._omission_candidates.items() if value.expires_at > now}
            if len(self._omission_candidates) >= 32:
                self._omission_candidates.pop(next(iter(self._omission_candidates)))
            self._omission_candidates[token] = _DiscoveryOmissionCandidate(
                workspace_id=prepared.workspace_id, selection_hash=odoo_capture_selection_set_hash(prepared.selections),
                actor=actor, expires_at=now + 15 * 60, links=links,
            )
        return token

    def take_discovery_omission(
        self, prepared: PreparedOdooCaptureAssessment, token: str, *, actor: Actor,
    ) -> tuple[OdooDiscoveryLink, ...]:
        """Consume an authenticated review token only for the same current capture plans."""
        self._authorization.require(actor, Capability.SOURCE_SELECT, workspace_id=prepared.workspace_id)
        with self._omission_lock:
            candidate = self._omission_candidates.pop(token, None)
        if (
            candidate is None or candidate.expires_at <= monotonic()
            or candidate.actor != actor or candidate.workspace_id != prepared.workspace_id
            or candidate.selection_hash != odoo_capture_selection_set_hash(prepared.selections)
            or not _eligible_discovery_omissions(prepared, candidate.links)
        ):
            raise WorkspaceError("The unavailable link review changed or expired. Count the source records again.")
        self.require_current_assessment(prepared)
        return candidate.links

    def capture(
        self,
        workspace_id: str,
        gateway: OdooSourceCapturePort,
        *,
        consume_page_factory: Callable[
            [OdooSourceCaptureRequest, OdooCaptureSelection],
            Callable[[OdooCapturePage], None],
        ],
        actor: Actor,
        cancellation: CancellationProbe | None = None,
        observe_matching_rows: Callable[[int], None] | None = None,
        model: str | None = None,
    ) -> OdooSourceCaptureResult:
        """Validate at both ends and pass each bounded typed page to one sink."""

        contexts = (self._context(workspace_id, actor=actor, model=model),)
        results = self._capture_contexts(
            workspace_id,
            gateway,
            contexts,
            consume_page_factory=consume_page_factory,
            cancellation=cancellation,
            observe_matching_rows=(
                (
                    lambda _selection, matching_rows: observe_matching_rows(
                        matching_rows
                    )
                )
                if observe_matching_rows is not None
                else None
            ),
        )
        return results[0]

    def capture_all(
        self,
        workspace_id: str,
        gateway: OdooSourceCapturePort,
        *,
        consume_page_factory: Callable[
            [OdooSourceCaptureRequest, OdooCaptureSelection],
            Callable[[OdooCapturePage], None],
        ],
        actor: Actor,
        cancellation: CancellationProbe | None = None,
        observe_matching_rows: Callable[[OdooCaptureSelection, int], None]
        | None = None,
        observe_relationship_recheck: Callable[[bool], None] | None = None,
    ) -> tuple[OdooSourceCaptureResult, ...]:
        """Capture the complete model set under one pair of live checks."""

        contexts = self._contexts(
            workspace_id,
            actor=actor,
            require_complete=True,
        )
        if any(
            request.capture_role is OdooCaptureRole.LINKED_ONLY
            for request, _, _ in contexts
        ):
            return self._capture_with_dependencies(
                workspace_id, gateway, contexts,
                consume_page_factory=consume_page_factory,
                cancellation=cancellation,
                observe_matching_rows=observe_matching_rows,
                observe_relationship_recheck=observe_relationship_recheck,
            )
        return self._capture_contexts(
            workspace_id,
            gateway,
            contexts,
            consume_page_factory=consume_page_factory,
            cancellation=cancellation,
            observe_matching_rows=observe_matching_rows,
        )

    def _capture_contexts(
        self,
        workspace_id: str,
        gateway: OdooSourceCapturePort,
        contexts: tuple[
            tuple[
                OdooSourceCaptureRequest,
                OdooSchemaCatalog,
                OdooCaptureSelection,
            ],
            ...,
        ],
        *,
        consume_page_factory: Callable[
            [OdooSourceCaptureRequest, OdooCaptureSelection],
            Callable[[OdooCapturePage], None],
        ],
        cancellation: CancellationProbe | None,
        observe_matching_rows: Callable[[OdooCaptureSelection, int], None]
        | None,
    ) -> tuple[OdooSourceCaptureResult, ...]:
        """Stream one or more plans while sharing bounded verification work."""

        first_request, schema, _ = contexts[0]
        protected_context = self._verify_start(
            gateway,
            first_request,
            schema,
            cancellation=cancellation,
        )
        results: list[OdooSourceCaptureResult] = []
        for request, _, selection in contexts:
            require_not_cancelled(cancellation)
            consume_page = consume_page_factory(request, selection)
            session = gateway.open_capture(
                request,
                protected_context,
                cancellation=cancellation,
            )
            if observe_matching_rows is not None:
                observe_matching_rows(selection, session.matching_rows)
            for page in session.pages():
                require_not_cancelled(cancellation)
                consume_page(page)
            accounting = session.accounting
            results.append(
                OdooSourceCaptureResult(
                    request=request,
                    selection=selection,
                    accounting=accounting,
                    matching_rows=session.matching_rows,
                )
            )

        require_not_cancelled(cancellation)
        self._require_current_contexts(workspace_id, contexts)
        self._verify_end(
            gateway,
            first_request,
            schema,
            protected_context,
            cancellation=cancellation,
        )
        require_not_cancelled(cancellation)
        return tuple(results)

    def _discover_dependencies(
        self,
        gateway: OdooSourceCapturePort,
        contexts: tuple[
            tuple[OdooSourceCaptureRequest, OdooSchemaCatalog, OdooCaptureSelection],
            ...,
        ],
        protected_context: ProtectedOdooReadContext,
        *,
        cancellation: CancellationProbe | None,
        observe_scan_page: Callable[[int, int], None] | None = None,
    ) -> ProtectedDependencyClosure:
        return discover_dependency_closure(
            tuple(request for request, _, _ in contexts),
            lambda request: gateway.scan_origins(
                request,
                protected_context,
                cancellation=cancellation,
                observe_page=observe_scan_page,
            ),
        )

    def _capture_with_dependencies(
        self,
        workspace_id: str,
        gateway: OdooSourceCapturePort,
        contexts: tuple[
            tuple[OdooSourceCaptureRequest, OdooSchemaCatalog, OdooCaptureSelection],
            ...,
        ],
        *,
        consume_page_factory: Callable[
            [OdooSourceCaptureRequest, OdooCaptureSelection],
            Callable[[OdooCapturePage], None],
        ],
        cancellation: CancellationProbe | None,
        observe_matching_rows: Callable[[OdooCaptureSelection, int], None] | None,
        observe_relationship_recheck: Callable[[bool], None] | None,
    ) -> tuple[OdooSourceCaptureResult, ...]:
        first_request, schema, _ = contexts[0]
        protected_context = self._verify_start(
            gateway, first_request, schema, cancellation=cancellation
        )
        closure = self._discover_dependencies(
            gateway, contexts, protected_context, cancellation=cancellation
        )
        if observe_matching_rows is not None:
            for request, _, selection in contexts:
                observe_matching_rows(
                    selection, len(closure.ids_by_model[request.model])
                )
        results: list[OdooSourceCaptureResult] = []
        for request, _, selection in contexts:
            require_not_cancelled(cancellation)
            expected_ids = closure.ids_by_model[request.model]
            consume_page = consume_page_factory(request, selection)
            if request.capture_role is OdooCaptureRole.ROOT:
                segments = (request,)
            else:
                segments = tuple(
                    replace(request, member_ids=expected_ids[index:index + 100])
                    for index in range(0, len(expected_ids), 100)
                )
            captured_batches: list[OdooOriginBatch] = []
            accounting_segments: list[OdooCaptureAccounting] = []
            completed_rows = 0
            for segment in segments:
                session = gateway.open_capture(
                    segment, protected_context, cancellation=cancellation
                )
                expected_segment_rows = (
                    len(expected_ids)
                    if segment.capture_role is OdooCaptureRole.ROOT
                    else len(segment.member_ids)
                )
                if session.matching_rows != expected_segment_rows:
                    raise OdooSourceCaptureConsistencyError(
                        "Odoo linked-record membership changed after discovery"
                    )
                for page in session.pages():
                    require_not_cancelled(cancellation)
                    rebased = replace(
                        page,
                        first_row_ordinal=completed_rows + page.first_row_ordinal,
                    )
                    consume_page(rebased)
                    captured_batches.append(rebased.origin_batch)
                accounting = session.accounting
                completed_rows += accounting.row_count
                accounting_segments.append(accounting)
            require_capture_matches_discovery(
                request, tuple(captured_batches), closure
            )
            now = datetime.now(UTC)
            accounting = OdooCaptureAccounting(
                high_water_id=max(
                    (item.high_water_id for item in accounting_segments), default=0
                ),
                row_count=completed_rows,
                page_count=sum(item.page_count for item in accounting_segments),
                record_request_count=sum(
                    item.record_request_count for item in accounting_segments
                ),
                response_limit_retry_count=sum(
                    item.response_limit_retry_count for item in accounting_segments
                ),
                response_bytes=sum(item.response_bytes for item in accounting_segments),
                normalized_bytes=sum(
                    item.normalized_bytes for item in accounting_segments
                ),
                capture_started_at=(
                    accounting_segments[0].capture_started_at
                    if accounting_segments else now
                ),
                capture_finished_at=(
                    accounting_segments[-1].capture_finished_at
                    if accounting_segments else now
                ),
                consistency=request.consistency,
                target_instance_assurance=request.target_instance_assurance,
                consistency_limitation=(
                    accounting_segments[0].consistency_limitation
                    if accounting_segments else "No linked records were selected"
                ),
                read_segment_count=len(accounting_segments),
            )
            results.append(OdooSourceCaptureResult(
                request=request,
                selection=selection,
                accounting=accounting,
                matching_rows=len(expected_ids),
            ))
        if observe_relationship_recheck is not None:
            observe_relationship_recheck(False)

        def observe_recheck_page(
            _completed_rows: int,
            _total_rows: int,
        ) -> None:
            if observe_relationship_recheck is not None:
                observe_relationship_recheck(True)

        end_closure = self._discover_dependencies(
            gateway,
            contexts,
            protected_context,
            cancellation=cancellation,
            observe_scan_page=(
                observe_recheck_page
                if observe_relationship_recheck is not None
                else None
            ),
        )
        if end_closure != closure:
            raise OdooSourceCaptureConsistencyError(
                "Odoo linked-record membership changed during capture. Freeze again."
            )
        self._require_current_contexts(workspace_id, contexts)
        self._verify_end(
            gateway, first_request, schema, protected_context,
            cancellation=cancellation,
        )
        require_not_cancelled(cancellation)
        return tuple(results)

    def assess(
        self,
        workspace_id: str,
        gateway: OdooSourceCapturePort,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
        model: str | None = None,
    ) -> OdooCaptureAssessment:
        """Count matching rows once without reading business-field values."""

        request, schema, _ = self._context(
            workspace_id,
            actor=actor,
            model=model,
        )
        protected_context = self._verify_start(
            gateway,
            request,
            schema,
            cancellation=cancellation,
        )
        matching_rows = gateway.count_matching(
            request,
            protected_context,
            limit=request.maximum_rows + 1,
            cancellation=cancellation,
        )
        require_not_cancelled(cancellation)
        return OdooCaptureAssessment(
            selection_hash=request.selection_hash,
            matching_rows=matching_rows,
            maximum_rows=request.maximum_rows,
            page_size=request.page_size,
            observed_at=datetime.now(UTC),
        )

    def assess_all(
        self,
        workspace_id: str,
        gateway: OdooSourceCapturePort,
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
    ) -> OdooCaptureSetAssessment:
        """Count every current model plan without reading business values."""

        prepared = self.prepare_assessment(workspace_id, actor=actor)
        assessment = self.assess_prepared(
            prepared,
            gateway,
            cancellation=cancellation,
        )
        self.require_current_assessment(prepared)
        return assessment

    def prepare_assessment(
        self,
        workspace_id: str,
        *,
        actor: Actor,
    ) -> PreparedOdooCaptureAssessment:
        """Build and authorize immutable inputs without contacting Odoo."""

        return PreparedOdooCaptureAssessment(
            workspace_id=workspace_id,
            contexts=self._contexts(
                workspace_id,
                actor=actor,
                require_complete=True,
            ),
        )

    def assess_prepared(
        self,
        prepared: PreparedOdooCaptureAssessment,
        gateway: OdooSourceCapturePort,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> OdooCaptureSetAssessment:
        """Perform only remote Odoo work using already prepared inputs."""

        contexts = prepared.contexts
        first_request, schema, _ = contexts[0]
        protected_context = self._verify_start(
            gateway,
            first_request,
            schema,
            cancellation=cancellation,
        )
        if any(
            request.capture_role is OdooCaptureRole.LINKED_ONLY
            for request, _, _ in contexts
        ):
            try:
                closure = self._discover_dependencies(
                    gateway, contexts, protected_context, cancellation=cancellation
                )
            except OdooSourceCaptureRowLimitExceeded as error:
                overflow_context = next((
                    context for context in contexts
                    if context[0].model == error.model
                ), None)
                if (
                    overflow_context is None
                    or overflow_context[0].maximum_rows != error.maximum_rows
                ):
                    raise
                request, _, selection = overflow_context
                observed_at = datetime.now(UTC)
                self._verify_end(
                    gateway, first_request, schema, protected_context,
                    cancellation=cancellation,
                )
                return OdooCaptureSetAssessment(
                    selection_hash=odoo_capture_selection_set_hash(
                        prepared.selections
                    ),
                    items=((
                        selection,
                        OdooCaptureAssessment(
                            selection_hash=request.selection_hash,
                            matching_rows=request.maximum_rows + 1,
                            maximum_rows=request.maximum_rows,
                            page_size=(
                                min(request.page_size, 100)
                                if request.capture_role is OdooCaptureRole.LINKED_ONLY
                                else request.page_size
                            ),
                            observed_at=observed_at,
                        ),
                    ),),
                )
            observed_at = datetime.now(UTC)
            items = tuple((
                selection,
                OdooCaptureAssessment(
                    selection_hash=request.selection_hash,
                    matching_rows=len(closure.ids_by_model[request.model]),
                    maximum_rows=request.maximum_rows,
                    page_size=(
                        min(request.page_size, 100)
                        if request.capture_role is OdooCaptureRole.LINKED_ONLY
                        else request.page_size
                    ),
                    observed_at=observed_at,
                ),
            ) for request, _, selection in contexts)
            self._verify_end(
                gateway, first_request, schema, protected_context,
                cancellation=cancellation,
            )
            return OdooCaptureSetAssessment(
                selection_hash=odoo_capture_selection_set_hash(
                    prepared.selections
                ),
                items=items,
            )
        observed_at = datetime.now(UTC)
        items = []
        for request, _, selection in contexts:
            require_not_cancelled(cancellation)
            matching_rows = gateway.count_matching(
                request,
                protected_context,
                limit=request.maximum_rows + 1,
                cancellation=cancellation,
            )
            items.append(
                (
                    selection,
                    OdooCaptureAssessment(
                        selection_hash=request.selection_hash,
                        matching_rows=matching_rows,
                        maximum_rows=request.maximum_rows,
                        page_size=request.page_size,
                        observed_at=observed_at,
                    ),
                )
            )
        return OdooCaptureSetAssessment(
            selection_hash=odoo_capture_selection_set_hash(
                prepared.selections
            ),
            items=tuple(items),
        )

    def require_current_assessment(
        self,
        prepared: PreparedOdooCaptureAssessment,
    ) -> None:
        """Reject a remote result if its local plan changed meanwhile."""

        self._require_current_contexts(
            prepared.workspace_id,
            prepared.contexts,
        )

    def sample(
        self,
        workspace_id: str,
        gateway: OdooSourceCapturePort,
        *,
        limit: int,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
        model: str | None = None,
    ) -> OdooCaptureSample:
        """Return a bounded, explicitly non-authoritative sample."""

        request, schema, _ = self._context(
            workspace_id,
            actor=actor,
            model=model,
        )
        protected_context = self._verify_start(
            gateway,
            request,
            schema,
            cancellation=cancellation,
        )
        result = gateway.sample(
            request,
            protected_context,
            limit=limit,
            cancellation=cancellation,
        )
        if not result.non_authoritative:
            raise OdooSourceCaptureConsistencyError(
                "Odoo capture sample claimed authoritative membership"
            )
        return result

    @staticmethod
    def _verify_start(
        gateway: OdooSourceCapturePort,
        request: OdooSourceCaptureRequest,
        schema: OdooSchemaCatalog,
        *,
        cancellation: CancellationProbe | None,
    ) -> ProtectedOdooReadContext:
        require_not_cancelled(cancellation)
        identity, protected_context = gateway.probe_identity(
            request,
            cancellation=cancellation,
        )
        _require_identity(request, identity)
        _require_live_schema(
            request,
            schema,
            gateway.probe_schema(
                request,
                protected_context,
                cancellation=cancellation,
            ),
        )
        return protected_context

    @staticmethod
    def _verify_end(
        gateway: OdooSourceCapturePort,
        request: OdooSourceCaptureRequest,
        schema: OdooSchemaCatalog,
        expected_context: ProtectedOdooReadContext,
        *,
        cancellation: CancellationProbe | None,
    ) -> None:
        end_identity, end_context = gateway.probe_identity(
            request,
            cancellation=cancellation,
        )
        _require_identity(request, end_identity)
        if end_context != expected_context:
            raise OdooSourceCaptureConsistencyError(
                "Odoo company access changed during capture"
            )
        _require_live_schema(
            request,
            schema,
            gateway.probe_schema(
                request,
                end_context,
                cancellation=cancellation,
            ),
        )

    def _require_current_contexts(
        self,
        workspace_id: str,
        contexts: tuple[
            tuple[
                OdooSourceCaptureRequest,
                OdooSchemaCatalog,
                OdooCaptureSelection,
            ],
            ...,
        ],
    ) -> None:
        """Recheck current local pointers once after a streamed capture set."""

        current_by_model = {
            item.model: item for item in self._current_selection_set(workspace_id)
        }
        current_schema = self._schemas.get_odoo_schema_catalog(workspace_id)
        if current_schema is None:
            raise OdooSourceCaptureConsistencyError(
                "Odoo capture selection or schema changed during capture"
            )
        for request, _, selection in contexts:
            current = current_by_model.get(selection.model)
            if (
                current is None
                or current.content_hash != request.selection_hash
                or current_schema.content_hash
                != request.expected_schema_scope_hash
            ):
                raise OdooSourceCaptureConsistencyError(
                    "Odoo capture selection or schema changed during capture"
                )

    def _contexts(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        require_complete: bool,
        review_inputs: tuple[
            WorkspaceState, OdooSchemaCatalog, tuple[OdooCaptureSelection, ...]
        ] | None = None,
        errors: dict[str, str] | None = None,
        capability: Capability = Capability.SOURCE_CAPTURE,
    ) -> tuple[
        tuple[
            OdooSourceCaptureRequest,
            OdooSchemaCatalog,
            OdooCaptureSelection,
        ],
        ...,
    ]:
        """Build every local request once without contacting Odoo."""

        access = self._authorization.require(
            actor,
            capability,
            workspace_id=workspace_id,
        )
        workspace_state = (
            review_inputs[0] if review_inputs is not None
            else self._workspaces.get(workspace_id)
        )
        if workspace_state.workspace_id != workspace_id:
            raise WorkspaceError("The capture review belongs to another workspace")
        if (
            workspace_state.status is not WorkspaceStatus.REGISTERED
            or workspace_state.source_mode is not SourceMode.ODOO
        ):
            raise WorkspaceError(
                "Live Odoo source capture requires a registered Odoo-source workspace"
            )
        selections = (
            review_inputs[2] if review_inputs is not None
            else self._current_selection_set(workspace_id)
        )
        schema = (
            review_inputs[1] if review_inputs is not None
            else self._schemas.get_odoo_schema_catalog(workspace_id)
        )
        if not selections or schema is None:
            raise WorkspaceError(
                "Save a current Odoo capture selection and live schema first"
            )
        if schema.workspace_id != workspace_id:
            raise WorkspaceError("The capture schema belongs to another workspace")
        if require_complete:
            self._require_complete_relationship_scope(workspace_id, schema)
        if require_complete and {item.model for item in selections} != {
            item.name for item in schema.models
        }:
            raise WorkspaceError(
                "Save a capture plan for every selected Odoo record type before "
                "checking or freezing records"
            )
        if (
            any(item.capture_role is OdooCaptureRole.LINKED_ONLY for item in selections)
            and not any(item.capture_role is OdooCaptureRole.ROOT for item in selections)
        ):
            raise WorkspaceError(
                "Choose at least one root Odoo record type before linked-only capture"
            )
        if schema.origin is not SchemaOrigin.LIVE_API:
            raise WorkspaceError(
                "Live Odoo source capture requires authenticated schema evidence"
            )
        contexts = []
        linked_models = frozenset(
            item.model for item in selections
            if item.capture_role is OdooCaptureRole.LINKED_ONLY
        )
        relationship_scope = (
            self._relationship_scopes.get_current_odoo_relationship_scope(
                workspace_id
            )
            if self._relationship_scopes is not None
            else None
        )
        allowed_relationships = (
            frozenset(
                item.identity
                for item in relationship_scope.decisions
                if item.action in {
                    OdooRelationshipCaptureAction.CAPTURE_LINKED,
                    OdooRelationshipCaptureAction.PRESERVE_LINKED,
                    OdooRelationshipCaptureAction.MATCH_EXISTING,
                }
            )
            if relationship_scope is not None
            else None
        )
        reference_models = (
            relationship_scope.reference_models
            if relationship_scope is not None
            else frozenset()
        )
        leaf_models = (
            relationship_scope.leaf_models
            if relationship_scope is not None
            else frozenset()
        )
        create_if_missing_models = (
            relationship_scope.create_if_missing_models
            if relationship_scope is not None
            else frozenset()
        )
        for selection in selections:
            try:
                if selection.data_version_id != access.data_version_id:
                    raise WorkspaceError(
                        "The Odoo capture selection belongs to another DataVersion"
                    )
                policy = odoo_source_policy_from_hash(selection.policy_hash)
                if policy is None or selection.max_rows != policy.max_rows:
                    raise WorkspaceError(
                        "Review and save the Odoo capture plan before reading records"
                    )
                contexts.append((
                    self._plan_for_selection(
                        access.project_id, selection, schema,
                        linked_models=linked_models,
                        allowed_relationships=allowed_relationships,
                        reference_models=reference_models,
                        leaf_models=leaf_models,
                        create_if_missing_models=create_if_missing_models,
                    ),
                    schema,
                    selection,
                ))
            except (OdooSourceCaptureConfigurationError, WorkspaceError) as error:
                if errors is None:
                    raise
                errors[selection.model] = str(error)
        require_consistent_odoo_capture_selection_set(selections)
        return tuple(contexts)

    def require_complete_relationship_scope(
        self,
        workspace_id: str,
        *,
        actor: Actor,
    ) -> None:
        """Block a final capture action while current schema has unseen edges."""

        self._authorization.require(
            actor,
            Capability.SOURCE_CAPTURE,
            workspace_id=workspace_id,
        )
        schema = self._schemas.get_odoo_schema_catalog(workspace_id)
        if schema is None:
            raise WorkspaceError("Capture the selected Odoo fields first")
        self._require_complete_relationship_scope(workspace_id, schema)

    def _require_complete_relationship_scope(
        self,
        workspace_id: str,
        schema: OdooSchemaCatalog,
    ) -> None:
        relationship_scope = (
            self._relationship_scopes.get_current_odoo_relationship_scope(
                workspace_id
            )
            if self._relationship_scopes is not None
            else None
        )
        relationship_review = review_relationship_scope(
            relationship_expansion_suggestions(
                propose_related_odoo_data(
                    schema.models,
                    include_selected=True,
                ),
                relationship_scope,
            ),
            relationship_scope,
        )
        if not relationship_review.complete:
            count = len(relationship_review.unresolved)
            raise WorkspaceError(
                f"Review {count} newly found Odoo relationship"
                f"{'s' if count != 1 else ''} before checking or "
                "freezing records"
            )

    def _plan_for_selection(
        self,
        project_id: str,
        selection: OdooCaptureSelection,
        schema: OdooSchemaCatalog,
        *,
        linked_models: frozenset[str],
        allowed_relationships: frozenset[tuple[str, str]] | None = None,
        reference_models: frozenset[str] = frozenset(),
        leaf_models: frozenset[str] = frozenset(),
        create_if_missing_models: frozenset[str] = frozenset(),
    ) -> OdooSourceCaptureRequest:
        clauses = None
        if selection.protected_filter_artifact_hash is not None:
            if self._capture_filters is None:
                raise WorkspaceError("Protected Odoo source filters are not configured")
            clauses = self._capture_filters.read(project_id, selection)
        request = plan_odoo_source_capture(
            selection, schema, protected_filter_clauses=clauses,
            linked_models=linked_models,
            allowed_relationships=allowed_relationships,
            reference_models=reference_models,
            leaf_models=leaf_models,
            create_if_missing_models=create_if_missing_models,
        )
        if selection.protected_discovery_omission_hash is None:
            return request
        if self._capture_filters is None:
            raise WorkspaceError("Protected Odoo link decisions are not configured")
        omissions = self._capture_filters.read_discovery_omissions(project_id, selection)
        fields = {field.name: field for model in schema.models if model.name == selection.model for field in model.fields}
        if any(link.field_name not in fields or fields[link.field_name].required for link in omissions):
            raise WorkspaceError("An approved omitted Odoo link is no longer optional. Review the relationship choices.")
        return replace(request, approved_discovery_omissions=omissions)

    def validate_current_plans(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        review_inputs: tuple[
            WorkspaceState, OdooSchemaCatalog, tuple[OdooCaptureSelection, ...]
        ] | None = None,
    ) -> tuple[OdooSourceCaptureRequest, ...]:
        """Validate current plans against the reviewed scope without Odoo I/O.

        A caller inside a bounded local operation can reuse its verified inputs.
        """

        return tuple(
            request for request, _, _ in self._contexts(
                workspace_id, actor=actor, require_complete=False,
                review_inputs=review_inputs,
            )
        )

    def review_current_plans(
        self, workspace_id: str, *, actor: Actor,
        workspace_state: WorkspaceState,
        schema: OdooSchemaCatalog,
        selections: tuple[OdooCaptureSelection, ...],
    ) -> dict[str, str]:
        """Review each plan against the saved scope using verified page inputs."""

        errors: dict[str, str] = {}
        try:
            self._contexts(
                workspace_id, actor=actor, require_complete=False,
                review_inputs=(workspace_state, schema, selections), errors=errors,
                capability=(
                    Capability.SOURCE_CAPTURE
                    if any(
                        item.protected_filter_artifact_hash is not None
                        or item.protected_discovery_omission_hash is not None
                        for item in selections
                    )
                    else Capability.PROJECT_VIEW
                ),
            )
        except (
            OdooCaptureContractError, OdooSourceCaptureConfigurationError, WorkspaceError
        ) as error:
            return {selection.model: str(error) for selection in selections}
        return errors

    def _context(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        model: str | None = None,
    ) -> tuple[
        OdooSourceCaptureRequest,
        OdooSchemaCatalog,
        OdooCaptureSelection,
    ]:
        contexts = self._contexts(
            workspace_id,
            actor=actor,
            require_complete=False,
        )
        if model is None:
            if len(contexts) != 1:
                raise WorkspaceError(
                    "Choose which Odoo record type to capture"
                )
            return contexts[0]
        else:
            selected = next(
                (
                    context
                    for context in contexts
                    if context[2].model == model
                ),
                None,
            )
            if selected is None:
                raise WorkspaceError(
                    "The requested Odoo record type has no current capture plan"
                )
            return selected

    def current_selections(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        require_complete: bool = False,
    ) -> tuple[OdooCaptureSelection, ...]:
        """Return the authorized, coherent current model-plan set."""

        self._authorization.require(
            actor,
            Capability.SOURCE_CAPTURE,
            workspace_id=workspace_id,
        )
        selections = self._current_selection_set(workspace_id)
        schema = self._schemas.get_odoo_schema_catalog(workspace_id)
        if not selections or schema is None:
            raise WorkspaceError(
                "Save a capture plan for each Odoo record type first"
            )
        if require_complete and {item.model for item in selections} != {
            item.name for item in schema.models
        }:
            raise WorkspaceError(
                "Save a capture plan for every selected Odoo record type before "
                "checking or freezing records"
            )
        return require_consistent_odoo_capture_selection_set(selections)

    def _current_selection_set(
        self,
        workspace_id: str,
    ) -> tuple[OdooCaptureSelection, ...]:
        return tuple(
            self._selections.get_current_odoo_capture_selections(workspace_id)
        )


def _require_identity(
    request: OdooSourceCaptureRequest,
    identity: OdooReadIdentity,
) -> None:
    if identity.target_hash != request.expected_connection_target_hash:
        raise OdooSourceCaptureAccessRefreshRequired(
            "The saved Odoo target no longer matches. Refresh Odoo details and "
            "review the change before reading records."
        )
    if identity.principal_hash != request.expected_read_principal_hash:
        raise OdooSourceCaptureAccessRefreshRequired(
            "The Odoo API user changed. Refresh Odoo details and review the "
            "change before reading records."
        )
    if identity.permission_hash != request.expected_read_permission_hash:
        raise OdooSourceCaptureAccessRefreshRequired(
            "The Odoo API user's read permissions changed. Refresh Odoo details "
            "and review the change before reading records."
        )
    if identity.context_hash != request.expected_context_hash:
        raise OdooSourceCaptureAccessRefreshRequired(
            "The saved Odoo access evidence uses an earlier verification format "
            "or the available company scope changed. Refresh Odoo details, then "
            "review and save the capture plan again. Your saved work is unchanged."
        )
    if identity.readable_models != request.schema_model_names:
        raise OdooSourceCaptureAccessRefreshRequired(
            "The Odoo model access scope changed. Refresh Odoo details and review "
            "the change before reading records."
        )


def _require_live_schema(
    request: OdooSourceCaptureRequest,
    stored: OdooSchemaCatalog,
    live: MetadataSnapshot,
) -> None:
    if (
        not live.complete
        or live.fingerprint.target_hash != request.expected_connection_target_hash
        or live.fingerprint.connection_mode != stored.connection_mode
        or live.fingerprint.database != stored.database
        or not assess_odoo_operation(
            live.fingerprint.odoo_version, OdooOperation.CAPTURE_SOURCE,
        ).allowed
        or set(live.models) != set(request.schema_model_names)
    ):
        raise OdooSourceCaptureConsistencyError(
            "Odoo capture schema target or model scope changed"
        )
    stored_models = {item.name: item for item in stored.models}
    for model_name, model in live.models.items():
        stored_model = stored_models[model_name]
        if set(model.fields) != {item.name for item in stored_model.fields} or tuple(
            model.unique_constraints
        ) != tuple(stored_model.unique_constraints):
            raise OdooSourceCaptureConsistencyError("Odoo capture schema changed")
        stored_fields = {item.name: item for item in stored_model.fields}
        for name, field in model.fields.items():
            if not _same_field(stored_fields[name], field):
                raise OdooSourceCaptureConsistencyError(
                    f"Odoo field details changed for {model_name}.{name}. "
                    "Review the current Odoo details before continuing."
                )


def _same_field(stored: SchemaField, live: FieldMetadata) -> bool:
    return (
        stored.name == live.name
        and stored.label == live.label
        and stored.type == live.type
        and stored.required == live.required
        and stored.readonly == live.readonly
        and stored.relation == live.relation
        and stored.relation_field == live.relation_field
        and same_odoo_selection_options(stored.selection, live.selection)
        and stored.stored == live.stored
        and stored.computed == live.computed
        and stored.has_inverse == live.has_inverse
        and stored.related == live.related
        and stored.translated == live.translated
        and stored.company_dependent == live.company_dependent
        and stored.searchable == live.searchable
        and stored.sortable == live.sortable
        and stored.exportable == live.exportable
        and stored.digits == live.digits
        and stored.currency_field == live.currency_field
    )
