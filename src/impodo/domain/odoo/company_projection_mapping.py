"""Bind accepted company projection contexts to explicitly reviewed destinations.

This internal contract checks supplied evidence; it does not retrieve Odoo
credentials, create workspaces, refresh authority, or permit writes. Callers
must authorize both workspaces, check the live destination generation and
re-probe the selected companies and model access around remote matching.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MappingProxyType

from impodo.domain.odoo.company import (
    OdooCompanySelection,
    odoo_company_context_hash,
)
from impodo.domain.odoo.company_mapping import OdooReviewedCompanyMapping
from impodo.domain.odoo.company_source_projection import (
    CompanyProjectionContext,
    CompanyProjectionModel,
)
from impodo.domain.odoo.company_transfer import (
    OdooCompanyTransferScopeError,
    OdooVerifiedCompanyChoice,
)
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_database_binding import OdooDatabaseBinding
from impodo.domain.project.foundation import require_aware, require_hash
from impodo.domain.serialization import content_hash
from impodo.domain.shared.models import OdooReadIdentity


@dataclass(frozen=True, slots=True, repr=False)
class CompanyMappedProjectionContext:
    """Protected source/destination singleton pair and reviewed root evidence.

    A root identifies potential shared effects; it is not an operation company.
    In particular, a branch-only selection must stay in that branch context.
    """

    source: CompanyProjectionContext
    destination_company: OdooCompanySelection
    destination_root_company_id: int
    destination_principal_hash: str
    destination_generation_hash: str
    destination_binding_hash: str
    mapping_hash: str
    source_package_hash: str
    acceptance_request_hash: str
    odoo_major: int

    @property
    def destination_context_hash(self) -> str:
        """Return the destination singleton read context, never its root."""
        return self.destination_company.context_hash

    def require_read_identity(
        self,
        identity: OdooReadIdentity,
        model_names: Sequence[str],
        *,
        previous: OdooReadIdentity | None = None,
    ) -> None:
        """Check the exact model set and company before and after matching.

        Company-choice evidence probes only res.company. A business-model
        permission hash includes a different readable-model set, so compare
        it with the corresponding business-model probe, not discovery.
        """
        models = tuple(sorted(set(model_names)))
        if not models or len(models) != len(model_names):
            raise OdooCompanyTransferScopeError(
                "Choose a distinct nonempty destination model read set."
            )
        self._require_identity(identity, models)
        if previous is not None:
            self._require_identity(previous, models)
            if replace(identity, observed_at=previous.observed_at) != previous:
                raise OdooCompanyTransferScopeError(
                    "Destination model access changed during matching. Check it again."
                )

    def _require_identity(
        self, identity: OdooReadIdentity, models: tuple[str, ...]
    ) -> None:
        require_hash(identity.permission_hash, "destination_read_permission_hash")
        require_aware(datetime.fromisoformat(identity.observed_at), "observed_at")
        if (
            identity.target_hash != self.destination_company.target_hash
            or identity.principal_hash != self.destination_principal_hash
            or identity.context_hash != self.destination_context_hash
            or identity.readable_models != models
        ):
            raise OdooCompanyTransferScopeError(
                "Destination matching needs the reviewed company and model read access."
            )


@dataclass(frozen=True, slots=True, repr=False)
class CompanyProjectionMapping:
    """Map one accepted source package into exact singleton destination views.

    The caller supplies the accepted scope and hashes from a successful
    projection receipt, and an independently checked destination choice and
    binding. A model must pass require_model before its context rows are used.
    """

    source_scope: OdooSourceCompanyScope
    source_package_hash: str
    acceptance_request_hash: str
    reviewed_mapping: OdooReviewedCompanyMapping
    destination_binding: OdooDatabaseBinding
    destination_choice: OdooVerifiedCompanyChoice
    source_scope_hash: str = field(kw_only=True)
    contexts: tuple[CompanyMappedProjectionContext, ...] = field(init=False)
    _contexts_by_hash: Mapping[str, CompanyMappedProjectionContext] = field(
        init=False, compare=False
    )
    _content_hash: str = field(init=False)
    _binding_hash: str = field(init=False)

    def __post_init__(self) -> None:
        require_hash(self.source_scope_hash, "source_scope_hash")
        require_hash(self.source_package_hash, "source_package_hash")
        require_hash(self.acceptance_request_hash, "acceptance_request_hash")
        if self.source_scope_hash != self.source_scope.content_hash:
            raise OdooCompanyTransferScopeError(
                "Company mapping needs the exact accepted source scope."
            )
        self.reviewed_mapping.require_current(
            self.source_scope, self.destination_binding, self.destination_choice
        )
        binding_hash = self.destination_binding.content_hash
        if binding_hash != self.reviewed_mapping.destination_binding.content_hash:
            raise OdooCompanyTransferScopeError(
                "The reviewed destination binding changed. Review companies again."
            )
        mapping_hash = self.reviewed_mapping.content_hash
        source = self.source_scope.choice.selected
        destination = self.destination_choice.selected
        source_by_id = {entry.company.company_id: entry for entry in source.companies}
        destination_by_id = {
            entry.company.company_id: entry for entry in destination.companies
        }
        assignments = {
            pair.source_company_id: pair.destination_company_id
            for pair in self.reviewed_mapping.pairs
        }
        contexts = tuple(
            CompanyMappedProjectionContext(
                source=CompanyProjectionContext(
                    scope_hash=self.source_scope_hash,
                    context_hash=odoo_company_context_hash(source_id, (source_id,)),
                    company_id=source_id,
                    root_company_id=source_by_id[source_id].root_company_id,
                    ordinal=ordinal,
                ),
                destination_company=destination_by_id[assignments[source_id]].company,
                destination_root_company_id=destination_by_id[
                    assignments[source_id]
                ].root_company_id,
                destination_principal_hash=destination.identity.principal_hash,
                destination_generation_hash=self.destination_binding.generation_hash,
                destination_binding_hash=binding_hash,
                mapping_hash=mapping_hash,
                source_package_hash=self.source_package_hash,
                acceptance_request_hash=self.acceptance_request_hash,
                odoo_major=source.odoo_major,
            )
            for ordinal, source_id in enumerate(source.context.allowed_company_ids)
        )
        object.__setattr__(self, "contexts", contexts)
        object.__setattr__(
            self,
            "_contexts_by_hash",
            MappingProxyType(
                {context.source.context_hash: context for context in contexts}
            ),
        )
        object.__setattr__(self, "_binding_hash", binding_hash)
        object.__setattr__(
            self,
            "_content_hash",
            content_hash(
                {
                    "contract_version": 1,
                    "kind": "ODOO_COMPANY_PROJECTION_MAPPING",
                    "source_scope_hash": self.source_scope_hash,
                    "source_package_hash": self.source_package_hash,
                    "acceptance_request_hash": self.acceptance_request_hash,
                    "reviewed_mapping_hash": mapping_hash,
                    "destination_binding_hash": binding_hash,
                }
            ),
        )

    @property
    def content_hash(self) -> str:
        """Bind the accepted source and exact reviewed destination evidence."""
        return self._content_hash

    def context_for(self, source_context_hash: str) -> CompanyMappedProjectionContext:
        """Resolve a selected source singleton in constant time."""
        context = self._contexts_by_hash.get(source_context_hash)
        if context is None:
            raise OdooCompanyTransferScopeError(
                "The source company context is outside this reviewed mapping."
            )
        return context

    def require_model(self, model: CompanyProjectionModel) -> None:
        """Bind a model once before its protected origin/context rows are used."""
        if (
            model.manifest.scope_hash != self.source_scope_hash
            or model.source_package_hash != self.source_package_hash
            or model.acceptance_request_hash != self.acceptance_request_hash
            or model.scope != self.source_scope
            or model.contexts != tuple(context.source for context in self.contexts)
        ):
            raise OdooCompanyTransferScopeError(
                "The source model does not belong to this accepted company mapping."
            )

    def require_current(
        self,
        destination_binding: OdooDatabaseBinding,
        destination_choice: OdooVerifiedCompanyChoice,
    ) -> None:
        """Reject changed supplied authority; observation time alone is not change."""
        if destination_binding.content_hash != self._binding_hash:
            raise OdooCompanyTransferScopeError(
                "The reviewed destination binding changed. Review companies again."
            )
        self.reviewed_mapping.require_current(
            self.source_scope, destination_binding, destination_choice
        )
