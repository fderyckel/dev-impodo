"""Compose the bounded JSON-2 reader with a reviewed model and company contexts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from impodo.adapters.odoo.connectors import (
    STABLE_ODOO_LANGUAGE,
    STABLE_ODOO_TIMEZONE,
    Json2Config,
    Json2ReadConnector,
    Transport,
)
from impodo.adapters.odoo_source_capture import (
    Json2OdooSourceCapture,
    OdooSourceCaptureSession,
    RawCaptureTransport,
)
from impodo.domain.odoo.company import odoo_company_context_hash
from impodo.domain.odoo.company_scoped_capture import (
    OdooCompanyCaptureProbe,
    OdooCompanyCaptureSelection,
    company_capture_contexts,
    qualify_company_model,
    qualify_company_read_identity,
)
from impodo.domain.odoo.contracts import MetadataRequest
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_capture import OdooCaptureFilterPolicy, OdooCaptureRole
from impodo.domain.odoo_source_capture import (
    CancellationProbe,
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureConsistencyError,
    OdooSourceCaptureRequest,
    require_not_cancelled,
)
from impodo.domain.shared.models import ProtectedOdooReadContext


class Json2CompanyScopedCapture:
    """Issue only the qualified company verification and bounded read operations."""

    def __init__(
        self,
        config: Json2Config,
        *,
        read_transport: Transport | None = None,
        capture_transport: RawCaptureTransport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._config = config
        self._read_transport = read_transport
        self._now = now
        self._capture = Json2OdooSourceCapture(
            config, transport=capture_transport, now=now
        )

    def recheck_scope(
        self,
        scope: OdooSourceCompanyScope,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> None:
        """Verify the same active hierarchy and original selection in a fresh read."""
        require_not_cancelled(cancellation)
        reader = Json2ReadConnector(
            self._config, transport=self._read_transport, now=self._now
        )
        saved = scope.choice
        checked = reader.verify_company_transfer_choice(
            saved.discovery,
            saved.selected.context.allowed_company_ids,
        )
        selected = checked.selected
        if (
            checked.database_scope_hash != saved.database_scope_hash
            or replace(
                selected,
                identity=replace(
                    selected.identity,
                    observed_at=saved.selected.identity.observed_at,
                ),
            )
            != saved.selected
        ):
            raise OdooSourceCaptureConsistencyError(
                "The source company choice changed."
            )
        require_not_cancelled(cancellation)

    def probe_context(
        self,
        scope: OdooSourceCompanyScope,
        selection: OdooCompanyCaptureSelection,
        context: ProtectedOdooReadContext,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> OdooCompanyCaptureProbe:
        """Qualify the selected model and exact company context from live metadata."""
        if context not in company_capture_contexts(scope):
            raise OdooSourceCaptureConfigurationError(
                "The model context is outside the saved company choice."
            )
        require_not_cancelled(cancellation)
        config = replace(
            self._config,
            context={
                "allowed_company_ids": list(context.allowed_company_ids),
                "active_test": False,
                "lang": STABLE_ODOO_LANGUAGE,
                "tz": STABLE_ODOO_TIMEZONE,
            },
        )
        reader = Json2ReadConnector(
            config, transport=self._read_transport, now=self._now
        )
        metadata = reader.get_model_metadata(
            (
                MetadataRequest(
                    selection.model, (), all_fields=True, include_unique_constraints=True
                ),
            ),
            include_create_defaults=False,
        )
        spec, schema = qualify_company_model(scope, selection, metadata)
        require_not_cancelled(cancellation)
        identity = reader.probe_read_identity(spec.readable_models)
        require_not_cancelled(cancellation)
        return OdooCompanyCaptureProbe(
            spec,
            qualify_company_read_identity(scope, context, identity, spec),
            schema,
        )

    def count_matching(
        self,
        request: OdooSourceCaptureRequest,
        context: ProtectedOdooReadContext,
        *,
        limit: int,
        cancellation: CancellationProbe | None = None,
    ) -> int:
        """Count the exact model projection using the shared capture boundary."""
        _require_company_request(request, context)
        return self._capture.count_matching(
            request, context, limit=limit, cancellation=cancellation
        )

    def open_capture(
        self,
        request: OdooSourceCaptureRequest,
        context: ProtectedOdooReadContext,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> OdooSourceCaptureSession:
        """Open a bounded high-water model stream with the verified context."""
        _require_company_request(request, context)
        return self._capture.open_capture(request, context, cancellation=cancellation)


def _require_company_request(
    request: OdooSourceCaptureRequest, context: ProtectedOdooReadContext
) -> None:
    if (
        "res.company" not in request.schema_model_names
        or request.filter_clauses
        or request.member_ids
        or request.capture_role is not OdooCaptureRole.ROOT
        or request.discovery_relationship_projection
        or request.filter_policy is not OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS
        or request.expected_context_hash
        != odoo_company_context_hash(
            context.primary_company_id,
            context.allowed_company_ids,
        )
    ):
        raise OdooSourceCaptureConfigurationError(
            "The company capture request is not qualified."
        )
