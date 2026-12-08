"""Read-only native readiness port for an exact group child dispatch scope."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from impodo.domain.execution.odoo_readback import OdooReadbackReader
from impodo.domain.execution.odoo_scope import OdooApiScope
from impodo.domain.execution.odoo_write import OdooIdentityLookup, OdooWriteExecutor
from impodo.domain.shared.models import OdooReadIdentity, OdooWriteIdentity
from impodo.domain.workspace.workbench import WorkspaceState


@dataclass(frozen=True, slots=True, repr=False)
class CompanyChildNativeProbe:
    """Separate authenticated read/write-access observations and read-only lookup."""

    read_identity: OdooReadIdentity
    write_identity: OdooWriteIdentity
    lookup: OdooIdentityLookup = field(repr=False)
    reader: OdooReadbackReader = field(repr=False)


class CompanyNativeProbeGateway(Protocol):
    def probe(
        self, workspace: WorkspaceState, secret: str, scope: OdooApiScope
    ) -> CompanyChildNativeProbe:
        """Probe the exact singleton using only native read/access methods."""
        ...


class CompanyNativeExecutionGateway(CompanyNativeProbeGateway, Protocol):
    def writer(self, workspace: WorkspaceState, secret: str, scope: OdooApiScope) -> OdooWriteExecutor:
        """Open the same shared native writer only after group admission."""
        ...
