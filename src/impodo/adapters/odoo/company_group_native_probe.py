"""Independently probe company write access and target IDs using closed native reads."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from impodo.adapters.odoo.connectors import (
    Json2Config,
    Json2ReadConnector,
    Json2WriteIdentityConnector,
    Transport,
    target_record_read_config,
)
from impodo.adapters.odoo.readback import Json2ReadbackReader
from impodo.adapters.odoo.writer import Json2WriteExecutor
from impodo.application.data_version.company_group_native_probe import (
    CompanyChildNativeProbe,
)
from impodo.domain.execution.odoo_readback import (
    MAX_READBACK_LOOKUPS,
    OdooReadbackError,
    OdooReadbackReader,
    ReadbackLookup,
)
from impodo.domain.execution.odoo_scope import OdooApiScope
from impodo.domain.execution.odoo_write import OdooIdentityLookupUnavailable
from impodo.domain.odoo.contracts import ConnectorConfigurationError
from impodo.domain.workspace.workbench import WorkspaceState


@dataclass(slots=True)
class ReadbackIdentityLookup:
    """Adapt bounded read-back records to the ordinary exact-ID crosswalk port."""

    reader: OdooReadbackReader

    @property
    def target_hash(self) -> str:
        return self.reader.target_hash

    @property
    def scope_hash(self) -> str:
        return self.reader.scope_hash

    def find_ids(
        self, model: str, domain: Sequence[tuple[str, str, Any]]
    ) -> tuple[int, ...]:
        return self.find_ids_many(model, (domain,))[0]

    def find_ids_many(
        self, model: str, domains: Sequence[Sequence[tuple[str, str, Any]]]
    ) -> tuple[tuple[int, ...], ...]:
        """Keep the reader's smaller bound even when the common crosswalk batches keys."""
        result = []
        try:
            for start in range(0, len(domains), MAX_READBACK_LOOKUPS):
                requests = tuple(
                    ReadbackLookup(tuple(domain))
                    for domain in domains[start : start + MAX_READBACK_LOOKUPS]
                )
                matches = self.reader.find_records_many(model, requests)
                if len(matches) != len(requests):
                    raise OdooReadbackError("Odoo read-back key coverage changed")
                result.extend(
                    tuple(record.odoo_id for record in rows) for rows in matches
                )
        except OdooReadbackError as error:
            raise OdooIdentityLookupUnavailable(
                "The reviewed Odoo identity lookup could not finish"
            ) from error
        return tuple(result)


class Json2CompanyNativeProbeGateway:
    """Use the shared read and write-identity adapters; construct no native writer."""

    def __init__(self, *, transport: Transport | None = None) -> None:
        self._transport = transport

    def probe(
        self, workspace: WorkspaceState, secret: str, scope: OdooApiScope
    ) -> CompanyChildNativeProbe:
        if (
            not secret.strip()
            or workspace.odoo_connection_mode is None
            or workspace.odoo_company is None
            or scope.creatable_models
        ):
            raise ConnectorConfigurationError(
                "Company native dispatch needs the exact existing-record scope"
            )
        config = target_record_read_config(
            Json2Config(
                base_url=workspace.odoo_base_url,
                database=workspace.odoo_database,
                api_key=secret,
                connection_mode=workspace.odoo_connection_mode.value,
                context=workspace.odoo_operation_context,
                retries=0,
            )
        )
        readable = tuple(item.model for item in scope.models)
        writable = tuple(item.model for item in scope.models if item.write_fields)
        if not writable:
            raise ConnectorConfigurationError(
                "This company child has no reviewed native updates"
            )
        read_identity = Json2ReadConnector(
            config, transport=self._transport
        ).probe_read_identity(readable)
        write_identity = Json2WriteIdentityConnector(
            config, transport=self._transport
        ).probe_write_identity(
            readable,
            writable,
            creatable_models=scope.creatable_models,
        )
        reader = (
            Json2ReadbackReader(config, scope)
            if self._transport is None
            else Json2ReadbackReader(config, scope, transport=self._transport)
        )
        return CompanyChildNativeProbe(
            read_identity, write_identity, ReadbackIdentityLookup(reader), reader
        )

    def writer(self, workspace: WorkspaceState, secret: str, scope: OdooApiScope) -> Json2WriteExecutor:
        """Use the existing bounded JSON-2 writer; caller owns execution admission."""
        if workspace.odoo_connection_mode is None or workspace.odoo_company is None or scope.creatable_models:
            raise ConnectorConfigurationError("Company native dispatch scope changed")
        config = target_record_read_config(Json2Config(base_url=workspace.odoo_base_url,
            database=workspace.odoo_database, api_key=secret,
            connection_mode=workspace.odoo_connection_mode.value, context=workspace.odoo_operation_context, retries=0))
        return Json2WriteExecutor(config, scope) if self._transport is None else Json2WriteExecutor(config, scope, transport=self._transport)
