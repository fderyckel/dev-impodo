"""Review explicit company mappings using independently verified hierarchies.

This is the local Package 3 planning prerequisite for multi-company transfer.
It does not admit a child run, confer write authority, or establish record
identity or membership. Numeric IDs stay within the protected planning path.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime

from impodo.domain.odoo.company_transfer import (
    OdooCompanyHierarchyEntry,
    OdooCompanyTransferScopeError,
    OdooVerifiedCompanyChoice,
)
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.project.foundation import require_aware, require_hash
from impodo.domain.serialization import content_hash


@dataclass(frozen=True, slots=True, order=True)
class OdooCompanyMappingPair:
    """One explicitly chosen pair, never inferred from matching numeric IDs."""

    source_company_id: int = field(repr=False)
    destination_company_id: int = field(repr=False)

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or value <= 0
            for value in (self.source_company_id, self.destination_company_id)
        ):
            raise OdooCompanyTransferScopeError(
                "Choose existing source and destination companies."
            )


def _company_hierarchy(
    choice: OdooVerifiedCompanyChoice,
) -> dict[int, OdooCompanyHierarchyEntry]:
    return {entry.company.company_id: entry for entry in choice.discovery.companies}


def _ancestor_ids(
    entry: OdooCompanyHierarchyEntry,
    hierarchy: Mapping[int, OdooCompanyHierarchyEntry],
) -> set[int]:
    ancestors: set[int] = set()
    while entry.parent_company_id is not None:
        parent_id = entry.parent_company_id
        ancestors.add(parent_id)
        entry = hierarchy[parent_id]
    return ancestors


def _validate_hierarchy(
    pairs: Mapping[int, int],
    source: OdooVerifiedCompanyChoice,
    destination: OdooVerifiedCompanyChoice,
) -> None:
    source_hierarchy = _company_hierarchy(source)
    destination_hierarchy = _company_hierarchy(destination)
    destination_ids = set(pairs.values())
    roots: dict[int, int] = {}
    for source_id, destination_id in pairs.items():
        source_entry = source_hierarchy[source_id]
        destination_entry = destination_hierarchy[destination_id]
        source_root = source_entry.root_company_id
        destination_root = destination_entry.root_company_id
        if (source_root == source_id) != (
            destination_root == destination_id
        ) or roots.setdefault(source_root, destination_root) != destination_root:
            raise OdooCompanyTransferScopeError(
                "Choose destination companies with compatible roots and branches."
            )
        # Preserve the relationships between selected ancestors. A branch may
        # be selected without its parent, but cannot be moved under another
        # mapped ancestor accidentally. Both choices already verify ancestry.
        source_ancestors = _ancestor_ids(source_entry, source_hierarchy)
        destination_ancestors = _ancestor_ids(destination_entry, destination_hierarchy)
        if {pairs[ancestor] for ancestor in source_ancestors if ancestor in pairs} != (
            destination_ancestors & destination_ids
        ):
            raise OdooCompanyTransferScopeError(
                "Choose destination companies with compatible reviewed ancestry."
            )


def _choice_hash(choice: OdooVerifiedCompanyChoice) -> str:
    """Bind exact checked access and hierarchy, ignoring repeat-probe time only."""
    return content_hash(
        asdict(
            replace(
                choice,
                discovery=replace(
                    choice.discovery,
                    identity=replace(
                        choice.discovery.identity,
                        observed_at="",
                    ),
                ),
                selected=replace(
                    choice.selected,
                    identity=replace(
                        choice.selected.identity,
                        observed_at="",
                    ),
                ),
            )
        )
    )


@dataclass(frozen=True, slots=True)
class OdooReviewedCompanyMapping:
    """A complete explicit mapping of the selected companies, not approval.

    The full source choice and independently verified destination access stay
    protected. A caller must assert current database authority before using
    the mapping and independently review each business record and child run.
    """

    source_scope: OdooSourceCompanyScope = field(repr=False)
    destination_binding: OdooDatabaseBinding = field(repr=False)
    destination_choice: OdooVerifiedCompanyChoice = field(repr=False)
    pairs: tuple[OdooCompanyMappingPair, ...] = field(repr=False)

    def __post_init__(self) -> None:
        source = self.source_scope.choice
        destination = self.destination_choice
        binding = self.destination_binding
        for value in (destination.discovery.identity, destination.selected.identity):
            require_hash(value.target_hash, "target_hash")
            require_hash(value.principal_hash, "principal_hash")
            require_hash(value.permission_hash, "permission_hash")
            require_aware(datetime.fromisoformat(value.observed_at), "observed_at")
        if (
            binding.role is not OdooDatabaseBindingRole.DESTINATION
            or binding.project_id != self.source_scope.project_id
            or binding.scope_hash != destination.database_scope_hash
            or binding.scope_hash == source.database_scope_hash
            or destination.selected.identity.target_hash
            == source.selected.identity.target_hash
            or destination.selected.odoo_major != source.selected.odoo_major
        ):
            raise OdooCompanyTransferScopeError(
                "Review companies on a separate compatible Odoo destination."
            )

        source_ids = source.selected.context.allowed_company_ids
        destination_ids = destination.selected.context.allowed_company_ids
        if len(self.pairs) != len(source_ids) or len(self.pairs) != len(
            destination_ids
        ):
            raise OdooCompanyTransferScopeError(
                "Map every selected company exactly once."
            )
        pairs = tuple(sorted(self.pairs))
        mapping = {
            pair.source_company_id: pair.destination_company_id for pair in pairs
        }
        if set(mapping) != set(source_ids) or set(mapping.values()) != set(
            destination_ids
        ):
            raise OdooCompanyTransferScopeError(
                "Map every selected company to a distinct existing company."
            )
        _validate_hierarchy(mapping, source, destination)
        object.__setattr__(self, "pairs", pairs)

    @property
    def content_hash(self) -> str:
        """Expose only the immutable binding hash to the control plane."""
        return content_hash(
            {
                "contract_version": 1,
                "kind": "ODOO_REVIEWED_COMPANY_MAPPING",
                "source_scope_hash": self.source_scope.content_hash,
                "destination_scope_hash": self.destination_binding.scope_hash,
                "destination_generation_hash": self.destination_binding.generation_hash,
                "destination_choice_hash": _choice_hash(self.destination_choice),
                "pairs": [asdict(pair) for pair in self.pairs],
            }
        )

    def require_current(
        self,
        source_scope: OdooSourceCompanyScope,
        destination_binding: OdooDatabaseBinding,
        destination_choice: OdooVerifiedCompanyChoice,
    ) -> None:
        """Reject changed scope, generation, company evidence or access."""
        current = replace(
            self,
            source_scope=source_scope,
            destination_binding=destination_binding,
            destination_choice=destination_choice,
        )
        if current.content_hash != self.content_hash:
            raise OdooCompanyTransferScopeError(
                "The company mapping changed. Check and review the destination companies again."
            )
