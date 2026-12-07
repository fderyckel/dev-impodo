"""Protected, selection-bound Odoo source predicates."""

from __future__ import annotations

from typing import Protocol

from ..domain.odoo_capture import (
    OdooCaptureFilterClause,
    OdooCaptureSelection,
    OdooDiscoveryLink,
)


class OdooCaptureFilterStore(Protocol):
    """Keep predicates and exact approved discovery omissions in protected evidence."""

    def put(
        self,
        project_id: str,
        *,
        selection_id: str,
        version: int,
        data_version_id: str,
        clauses: tuple[OdooCaptureFilterClause, ...],
    ) -> str:
        """Return the encrypted artifact hash for a new selection version."""

        ...

    def read(
        self,
        project_id: str,
        selection: OdooCaptureSelection,
    ) -> tuple[OdooCaptureFilterClause, ...]:
        """Fail closed if the bound artifact is missing or changed."""

        ...

    def put_discovery_omissions(
        self,
        project_id: str,
        *,
        selection_id: str,
        version: int,
        data_version_id: str,
        links: tuple[OdooDiscoveryLink, ...],
    ) -> str:
        """Return the protected artifact hash for explicitly approved missing links."""
        ...

    def read_discovery_omissions(
        self, project_id: str, selection: OdooCaptureSelection,
    ) -> tuple[OdooDiscoveryLink, ...]:
        """Read only the exact authenticated link approval for this plan version."""
        ...
