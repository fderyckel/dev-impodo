"""Reuse the closed JSON-2 read gateway for bounded native Account evidence."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from impodo.adapters.odoo.connectors import Json2Config, Json2ReadConnector, Transport
from impodo.adapters.odoo.readback import Json2ReadbackReader
from impodo.application.odoo_generation_fence import GenerationFencedOdooReadbackReader
from impodo.domain.execution.odoo_readback import OdooReadbackError, OdooReadbackReader
from impodo.domain.execution.odoo_scope import OdooApiScope, OdooModelScope
from impodo.domain.mapping.source_record_identity import SOURCE_EXTERNAL_IDS_FIELD
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_transfer import qualified_company_transfer_major
from impodo.domain.shared.models import OdooReadIdentity

_READABLE_MODELS = ("account.account", "account.code.mapping", "res.company")
_ACCOUNT_SCOPE = OdooModelScope(
    "account.account",
    read_fields=("account_type", "code", "company_ids", "name"),
    lookup_fields=(SOURCE_EXTERNAL_IDS_FIELD,),
)


def _guard(require_current: Callable[[], None]) -> None:
    try:
        require_current()
    except Exception as error:
        raise OdooReadbackError("The Account read-back binding changed.") from error


@dataclass(slots=True, repr=False)
class _AccountReadbackSession:
    read_identity: OdooReadIdentity
    reader: OdooReadbackReader
    _fresh_identity: Callable[[], OdooReadIdentity]

    def finish(self) -> OdooReadIdentity:
        return self._fresh_identity()


@dataclass(frozen=True, slots=True, repr=False)
class Json2CompanyAccountReadbackGateway:
    """Read-only adapter over the shared reader, connector, and generation fence.

    No journal, credential persistence, or local storage is owned here.
    """

    config: Json2Config
    transport: Transport | None = None

    def __post_init__(self) -> None:
        if self.config.context and dict(self.config.context) != {"active_test": False}:
            raise OdooReadbackError("Account read-back requires an unscoped endpoint.")

    def recheck_company_choice(
        self, mapping: CompanyProjectionMapping, require_current: Callable[[], None]
    ) -> None:
        """Recheck the presented discovery and selected hierarchy via the connector."""
        _guard(require_current)
        connector = Json2ReadConnector(self.config, transport=self.transport)
        choice = connector.verify_company_transfer_choice(
            mapping.destination_choice.discovery,
            mapping.destination_choice.selected.context.allowed_company_ids,
        )
        _guard(require_current)
        mapping.require_current(mapping.destination_binding, choice)

    def begin_context(
        self,
        mapping: CompanyProjectionMapping,
        company_ids: tuple[int, ...],
        scope: OdooApiScope,
        require_current: Callable[[], None],
    ) -> _AccountReadbackSession:
        """Return only the exact reviewed read capabilities, never a writer."""
        selected = mapping.destination_choice.selected.context.allowed_company_ids
        if (
            not company_ids
            or (
                company_ids != selected
                and (len(company_ids) != 1 or company_ids[0] not in selected)
            )
            or any(type(item) is not int or item <= 0 for item in company_ids)
            or scope.models != (_ACCOUNT_SCOPE,)
            or scope.creatable_models
        ):
            raise OdooReadbackError("Account read-back is outside the reviewed scope.")
        scoped = replace(
            self.config,
            context={
                "allowed_company_ids": list(company_ids),
                "active_test": False,
            },
        )

        def fresh_identity() -> OdooReadIdentity:
            _guard(require_current)
            connector = Json2ReadConnector(scoped, transport=self.transport)
            identity = connector.probe_read_identity(_READABLE_MODELS)
            fingerprint = connector.get_target_fingerprint()
            _guard(require_current)
            if (
                fingerprint.target_hash
                != mapping.destination_choice.selected.identity.target_hash
                or qualified_company_transfer_major(fingerprint.odoo_version)
                != mapping.destination_choice.selected.odoo_major
            ):
                raise OdooReadbackError("The Account read-back endpoint changed.")
            return identity

        identity = fresh_identity()
        reader = (
            Json2ReadbackReader(scoped, scope, transport=self.transport)
            if self.transport is not None
            else Json2ReadbackReader(scoped, scope)
        )
        return _AccountReadbackSession(
            identity,
            GenerationFencedOdooReadbackReader(reader, require_current),
            fresh_identity,
        )
