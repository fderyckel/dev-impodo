"""Fence shared destination matching against a reviewed company group.

Only the existing JSON-2 read methods are used. Each mapped singleton owns
one operation-local connector and fresh closing metadata/access evidence;
metadata descriptors must agree across the company group. Nothing accesses
local stores or grants write authority while these remote calls run.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime

from impodo.adapters.odoo.company_destination_scalar_reads import (
    CompanyDestinationScalarBudget,
    CompanyDestinationScalarReads,
)
from impodo.adapters.odoo.connectors import (
    Json2Config,
    Json2ReadConnector,
    Transport,
    target_record_read_config,
)
from impodo.application.data_version.company_destination_gateway import (
    CompanyDestinationMatchingSession,
)
from impodo.application.destination_matching_service import (
    DESTINATION_MATCH_RECORD_LIMIT,
    DestinationMatchReader,
)
from impodo.domain.odoo.company_destination_values import CompanyDestinationScalarRecord
from impodo.domain.odoo.company_projection_mapping import (
    CompanyMappedProjectionContext,
    CompanyProjectionMapping,
)
from impodo.domain.odoo.company_source_projection import CompanyProjectionModel
from impodo.domain.odoo.company_transfer import qualified_company_transfer_major
from impodo.domain.odoo.contracts import (
    ConnectorConfigurationError,
    ConnectorIncompleteResultError,
    MetadataRequest,
    MetadataSnapshot,
    RecordRequest,
    RecordSnapshot,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.shared.models import (
    ModelMetadata,
    OdooReadIdentity,
    TargetFingerprint,
)
from impodo.domain.workspace.workbench import (
    WorkspaceState,
    transfer_destination_workspace,
)


def _require_target(
    workspace: WorkspaceState,
    fingerprint: TargetFingerprint,
    major: int,
) -> None:
    if (
        fingerprint.target_hash != workspace.destination_verified_target_hash
        or fingerprint.connection_mode
        != str(workspace.destination_odoo_connection_mode)
        or fingerprint.database != workspace.destination_odoo_database
        or qualified_company_transfer_major(fingerprint.odoo_version) != major
    ):
        raise ConnectorIncompleteResultError(
            "The reviewed destination target or Odoo version changed."
        )


def _require_metadata(
    metadata: MetadataSnapshot,
    models: tuple[str, ...],
) -> None:
    if (
        not metadata.complete
        or set(metadata.models) != set(models)
        or "Odoo unique-constraint access unavailable" in metadata.limitations
        or any(name != model.model for name, model in metadata.models.items())
        or not set(metadata.create_defaults).issubset(metadata.models)
    ):
        raise ConnectorIncompleteResultError(
            "The destination matching metadata is incomplete."
        )


def _metadata_same(current: MetadataSnapshot, previous: MetadataSnapshot) -> bool:
    """Compare immutable metadata evidence, not observation timestamps."""
    return (
        current.models == previous.models
        and current.create_defaults == previous.create_defaults
        and current.limitations == previous.limitations
        and current.reference_evidence == previous.reference_evidence
        and current.company_checks == previous.company_checks
        and current.fingerprint.module_versions == previous.fingerprint.module_versions
    )


def _require_requests(
    models: tuple[str, ...],
    metadata_requests: tuple[MetadataRequest, ...],
    record_requests: tuple[RecordRequest, ...],
) -> None:
    """Retain the shared matcher's exact bounded, all-field metadata scope."""
    if (
        tuple(request.model for request in metadata_requests) != models
        or any(
            not request.all_fields or not request.include_unique_constraints
            for request in metadata_requests
        )
        or any(
            request.model not in models
            or not request.fields
            or len(set(request.fields)) != len(request.fields)
            or not request.domain
            or request.external_ids
            or type(request.limit) is not int
            or not 1 <= request.limit <= DESTINATION_MATCH_RECORD_LIMIT
            for request in record_requests
        )
    ):
        raise ConnectorConfigurationError(
            "A destination matching request exceeds the reviewed model or record scope."
        )


class _CompanyMatchingSession:
    """A single company's exact bounded requests and closing read evidence."""

    def __init__(
        self,
        workspace: WorkspaceState,
        api_key: str,
        context: CompanyMappedProjectionContext,
        mapping: CompanyProjectionMapping,
        models: tuple[str, ...],
        connector_factory: Callable[[WorkspaceState], Json2ReadConnector],
        observe_metadata: Callable[[Mapping[str, ModelMetadata]], None],
        complete: Callable[[], None],
        cancellation: CancellationProbe | None,
        scalar_budget: CompanyDestinationScalarBudget,
    ) -> None:
        self._workspace = workspace
        self._api_key = api_key
        self._context = context
        self._models = models
        self._connector_factory = connector_factory
        self._observe_metadata = observe_metadata
        self._complete = complete
        self._cancellation = cancellation
        self._connector = self._connector_factory(workspace)
        self._metadata_requests: tuple[MetadataRequest, ...] | None = None
        self._metadata: MetadataSnapshot | None = None
        self._scalar_reads = CompanyDestinationScalarReads(
            mapping, context, models, self._connector, cancellation, scalar_budget
        )
        self._finished = False
        require_not_cancelled(cancellation)
        self._identity = self._connector.probe_read_identity(models)
        _require_target(
            workspace, self._connector.get_target_fingerprint(), context.odoo_major
        )
        context.require_read_identity(self._identity, models)
        require_not_cancelled(cancellation)

    @property
    def read_identity(self) -> OdooReadIdentity:
        """The actual pre-matching singleton model-access probe."""
        return self._identity

    @property
    def reader(self) -> DestinationMatchReader:
        """Expose the existing shared matcher reader signature only."""
        return self._read

    def _read(
        self,
        workspace_state: WorkspaceState,
        api_key: str,
        metadata_requests: tuple[MetadataRequest, ...],
        record_requests: tuple[RecordRequest, ...],
        /,
    ) -> tuple[MetadataSnapshot, RecordSnapshot]:
        require_not_cancelled(self._cancellation)
        if (
            self._finished
            or self._scalar_reads.comparison_started
            or workspace_state != self._workspace
            or api_key != self._api_key
        ):
            raise ConnectorConfigurationError(
                "The destination matching session changed or is closed."
            )
        _require_requests(self._models, metadata_requests, record_requests)
        if (
            self._metadata_requests is not None
            and self._metadata_requests != metadata_requests
        ):
            raise ConnectorConfigurationError(
                "The destination matching metadata scope changed."
            )
        metadata = self._connector.get_model_metadata(metadata_requests)
        _require_target(self._workspace, metadata.fingerprint, self._context.odoo_major)
        _require_metadata(metadata, self._models)
        self._observe_metadata(metadata.models)
        if self._metadata is not None and not _metadata_same(metadata, self._metadata):
            raise ConnectorIncompleteResultError(
                "The destination matching metadata changed during the company read."
            )
        require_not_cancelled(self._cancellation)
        records = self._connector.get_records(record_requests)
        _require_target(self._workspace, records.fingerprint, self._context.odoo_major)
        expected_fields = {
            request.model: tuple(name for name in request.fields if name != "id")
            for request in record_requests
        }
        if (
            not records.complete
            or metadata.fingerprint != records.fingerprint
            or set(records.records) != set(expected_fields)
            or records.requested_fields != expected_fields
        ):
            raise ConnectorIncompleteResultError(
                "The destination matching record evidence is incomplete."
            )
        require_not_cancelled(self._cancellation)
        self._metadata = metadata
        self._metadata_requests = metadata_requests
        self._scalar_reads.remember(records)
        return metadata, records

    def read_scalar_values(
        self, model: CompanyProjectionModel, target_ids: tuple[int, ...]
    ) -> tuple[CompanyDestinationScalarRecord, ...]:
        """Extend the active singleton's exact match evidence before closing."""
        if self._finished or self._metadata is None:
            raise ConnectorConfigurationError(
                "Complete destination matching before comparing values."
            )
        return self._scalar_reads.read(model, target_ids, self._metadata)

    def finish(self) -> OdooReadIdentity:
        """Check a fresh connector including uncached version, metadata and access."""
        require_not_cancelled(self._cancellation)
        if (
            self._finished
            or self._scalar_reads.failed
            or self._metadata is None
            or self._metadata_requests is None
        ):
            raise ConnectorConfigurationError(
                "Complete one destination matching read before closing its session."
            )
        fresh = self._connector_factory(self._workspace)
        metadata = fresh.get_model_metadata(self._metadata_requests)
        _require_target(self._workspace, metadata.fingerprint, self._context.odoo_major)
        _require_metadata(metadata, self._models)
        if not _metadata_same(metadata, self._metadata):
            raise ConnectorIncompleteResultError(
                "The destination matching metadata changed after the company read."
            )
        self._observe_metadata(metadata.models)
        require_not_cancelled(self._cancellation)
        identity = fresh.probe_read_identity(self._models)
        self._context.require_read_identity(
            identity, self._models, previous=self._identity
        )
        require_not_cancelled(self._cancellation)
        self._complete()
        self._finished = True
        self._scalar_reads.clear()
        return identity


class Json2CompanyDestinationMatchingGateway:
    """Bind one read-only group to its admitted persisted destination state."""

    def __init__(
        self,
        workspace: WorkspaceState,
        api_key: str,
        *,
        transport: Transport | None = None,
        now: Callable[[], datetime] | None = None,
        cancellation: CancellationProbe | None = None,
    ) -> None:
        if not workspace.destination_verified or not api_key.strip():
            raise ConnectorConfigurationError(
                "Review the destination connection and transfer key before matching."
            )
        self._workspace = workspace
        self._api_key = api_key
        self._transport = transport
        self._now = now
        self._cancellation = cancellation
        self._mapping_hash: str | None = None
        self._models: tuple[str, ...] | None = None
        self._metadata_models: Mapping[str, ModelMetadata] | None = None
        self._completed: set[str] = set()
        self._active: str | None = None
        self._closed = False
        self._scalar_budget = CompanyDestinationScalarBudget()

    def _connector(self, workspace: WorkspaceState) -> Json2ReadConnector:
        if workspace.odoo_connection_mode is None:
            raise ConnectorConfigurationError(
                "Configure the reviewed destination before matching."
            )
        return Json2ReadConnector(
            target_record_read_config(
                Json2Config(
                    base_url=workspace.odoo_base_url,
                    database=workspace.odoo_database,
                    api_key=self._api_key,
                    connection_mode=workspace.odoo_connection_mode.value,
                    context=workspace.odoo_operation_context,
                )
            ),
            transport=self._transport,
            now=self._now,
        )

    def _require_mapping(self, mapping: CompanyProjectionMapping) -> None:
        binding = self._workspace.destination_database_binding
        if (
            self._closed
            or binding is None
            or binding != mapping.destination_binding
            or self._workspace.workspace_id != binding.workspace_id
            or self._workspace.destination_verified_target_hash
            != mapping.destination_choice.selected.identity.target_hash
            or self._workspace.destination_verified_read_principal_hash
            != mapping.destination_choice.selected.identity.principal_hash
            or qualified_company_transfer_major(
                self._workspace.destination_verified_odoo_version
            )
            != mapping.destination_choice.selected.odoo_major
            or (
                self._mapping_hash is not None
                and self._mapping_hash != mapping.content_hash
            )
        ):
            raise ConnectorConfigurationError(
                "The destination matching reviewed authority changed."
            )

    def recheck_company_choice(self, mapping: CompanyProjectionMapping) -> None:
        """Verify the exact mapped company group before and after its sessions."""
        require_not_cancelled(self._cancellation)
        self._require_mapping(mapping)
        closing = self._mapping_hash is not None
        if self._active is not None or (
            closing
            and self._completed
            != {context.source.context_hash for context in mapping.contexts}
        ):
            raise ConnectorConfigurationError(
                "Complete every reviewed destination company read before the final check."
            )
        reader = self._connector(
            replace(transfer_destination_workspace(self._workspace), odoo_company=None)
        )
        choice = mapping.destination_choice
        fresh = reader.verify_company_transfer_choice(
            choice.discovery, choice.selected.context.allowed_company_ids
        )
        mapping.require_current(mapping.destination_binding, fresh)
        require_not_cancelled(self._cancellation)
        self._mapping_hash = mapping.content_hash
        self._closed = closing

    def _observe_metadata(self, models: Mapping[str, ModelMetadata]) -> None:
        if self._metadata_models is None:
            self._metadata_models = models
        elif self._metadata_models != models:
            raise ConnectorIncompleteResultError(
                "The destination matching model descriptors differ between companies."
            )

    def begin_context(
        self,
        mapping: CompanyProjectionMapping,
        context: CompanyMappedProjectionContext,
        models: tuple[str, ...],
    ) -> CompanyDestinationMatchingSession:
        """Begin a singleton destination session from the exact reviewed mapping."""
        require_not_cancelled(self._cancellation)
        self._require_mapping(mapping)
        key = context.source.context_hash
        if (
            self._mapping_hash is None
            or self._active is not None
            or key in self._completed
            or mapping.context_for(key) != context
            or not models
            or tuple(sorted(set(models))) != models
            or (self._models is not None and self._models != models)
        ):
            raise ConnectorConfigurationError(
                "Choose one unchecked reviewed destination company and its exact matching models."
            )
        workspace = replace(
            transfer_destination_workspace(
                replace(
                    self._workspace, destination_company=context.destination_company
                )
            ),
            intended_models=models,
        )

        def completed() -> None:
            if self._active != key:
                raise ConnectorConfigurationError(
                    "The destination matching session is no longer current."
                )
            self._completed.add(key)
            self._active = None

        session = _CompanyMatchingSession(
            workspace,
            self._api_key,
            context,
            mapping,
            models,
            self._connector,
            self._observe_metadata,
            completed,
            self._cancellation,
            self._scalar_budget,
        )
        self._models = models
        self._active = key
        return session
