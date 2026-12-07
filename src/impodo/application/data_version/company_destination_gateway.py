"""Read-only destination matching ports for an admitted company group.

The gateway owns actual remote identity and metadata checks. It may not load
local state, open a database owner, or authorize a destination write.
"""

from __future__ import annotations

from typing import Protocol

from impodo.application.destination_matching_service import DestinationMatchReader
from impodo.domain.odoo.company_destination_values import CompanyDestinationScalarRecord
from impodo.domain.odoo.company_projection_mapping import (
    CompanyMappedProjectionContext,
    CompanyProjectionMapping,
)
from impodo.domain.odoo.company_source_projection import CompanyProjectionModel
from impodo.domain.shared.models import OdooReadIdentity


class CompanyDestinationMatchingSession(Protocol):
    """One singleton read session with a final fresh identity/schema check."""

    @property
    def read_identity(self) -> OdooReadIdentity: ...

    @property
    def reader(self) -> DestinationMatchReader: ...

    def read_scalar_values(
        self, model: CompanyProjectionModel, target_ids: tuple[int, ...]
    ) -> tuple[CompanyDestinationScalarRecord, ...]:
        """Read captured scalar fields for exact matched IDs in this singleton."""
        ...

    def finish(self) -> OdooReadIdentity:
        """Re-probe current metadata and access; fail closed on changes."""
        ...


class CompanyDestinationMatchingGateway(Protocol):
    """Surround the shared matcher with read-only group/context fences."""

    def recheck_company_choice(self, mapping: CompanyProjectionMapping) -> None:
        """Re-verify the exact reviewed destination company choice."""
        ...

    def begin_context(
        self,
        mapping: CompanyProjectionMapping,
        context: CompanyMappedProjectionContext,
        models: tuple[str, ...],
    ) -> CompanyDestinationMatchingSession:
        """Verify singleton business-model access and open one read session."""
        ...
