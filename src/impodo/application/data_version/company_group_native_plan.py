"""Restore group-owned scalar dispatch inputs without inventing an ordinary snapshot."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import Any

from impodo.application.data_version.company_group_approval_contracts import (
    CompanyGroupApprovalReceipt,
)
from impodo.application.data_version.company_group_child_contracts import (
    CompanyGroupChildDraft,
)
from impodo.application.data_version.company_group_child_plan import (
    CompanyChildScopedMemberships,
    company_child_membership_expectations,
    company_child_parent_bindings,
    restore_company_compiled_schedule,
    restore_company_scoped_memberships,
)
from impodo.application.data_version.company_group_compiled_contracts import (
    CompanyCompiledChildReference,
    CompanyCompiledDraftReceipt,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.application.workspace.execution.identity_resolution import (
    identity_cache_key,
)
from impodo.domain.execution.odoo_readback import (
    MAX_READBACK_RECORD_IDS,
    OdooReadbackError,
    OdooReadbackReader,
)
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution_snapshot import (
    ExecutionDataset,
    ExecutionRow,
    RelationshipPlan,
    RestoredExecutionSchedule,
)
from impodo.domain.odoo_source_capture import (
    OdooSourceCaptureError,
    decode_odoo_capture_relationship,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    require_hash,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.models import (
    BusinessReference,
    OdooReadIdentity,
    target_record_binding_hash,
)


@dataclass(frozen=True, slots=True, repr=False)
class CompanyChildNativePlan:
    """One actual protected child plan against its exact approved singleton.

    This satisfies ScheduledNativeExecutionPlan, but is not an ordinary
    ExecutionSnapshot or an authority to start native transport.
    """

    child: CompanyGroupChildDraft
    compiled_plan_hash: str
    mask_hash: str
    target_setup_hash: str
    group_approval_hash: str
    group_draft_hash: str
    credential_binding_hash: str
    target_generation_hash: str
    read_identity: OdooReadIdentity
    schedule: RestoredExecutionSchedule
    scoped_memberships: tuple[CompanyChildScopedMemberships, ...] = ()
    _membership_by_row: Mapping[str, tuple[str, str]] = field(
        init=False, repr=False, compare=False
    )
    _read_only_fields: tuple[tuple[str, str], ...] = field(
        init=False, repr=False, compare=False
    )
    _native_scope_hash: str = field(init=False, repr=False, compare=False)
    _parent_bindings: Mapping[BusinessReference, ExecutionRow] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        for value in (
            self.compiled_plan_hash,
            self.mask_hash,
            self.target_setup_hash,
            self.group_approval_hash,
            self.group_draft_hash,
            self.credential_binding_hash,
            self.target_generation_hash,
            self.read_identity.target_hash,
            self.read_identity.context_hash,
            self.read_identity.principal_hash,
            self.read_identity.permission_hash,
        ):
            require_hash(value, "company_native_plan_hash")
        if (
            self.read_identity.context_hash
            != self.child.projection.destination_context_hash
            or self.read_identity.readable_models
            != tuple(sorted({item.target_model for item in self.datasets}))
            or self.relationship_plan.edge_count
            or self.relationship_plan.completion_count
            or self.relationship_plan.blocker_count
            or any(item.dependencies for item in self.datasets)
            or any(
                row.disposition not in {"UPDATE", "UNCHANGED"}
                or row.proposed_external_id
                or not row.target_binding_hash
                or any(
                    field.kind != "scalar"
                    or field.action not in {"SET_VALUE", "SET_NULL"}
                    for field in row.fields
                )
                for row in self.rows
            )
        ):
            raise MigrationFoundationError(
                "Company native dispatch scope is not qualified"
            )
        expected = company_child_membership_expectations(
            self.datasets, self.rows, self.scoped_memberships,
        )
        object.__setattr__(self, "_membership_by_row", MappingProxyType(expected))
        object.__setattr__(
            self, "_read_only_fields",
            tuple(sorted({
                (row.target_model, expected[row.row_id][0])
                for row in self.rows if row.row_id in expected
            })),
        )
        object.__setattr__(
            self, "_parent_bindings",
            MappingProxyType(
                company_child_parent_bindings(self.datasets, self.rows)
                if any(dataset.scope_fields for dataset in self.datasets) or any(row.business_scope for row in self.rows)
                else {}
            ),
        )

        object.__setattr__(
            self, "_native_scope_hash",
            execution_api_scope(self).semantic_hash if expected else "",
        )

    @property
    def native_scope_hash(self) -> str:
        """Bound direct-member scope, derived once rather than per packet."""
        return self._native_scope_hash

    @property
    def reviewed_read_only_fields(self) -> tuple[tuple[str, str], ...]:
        """The common API scope admits only these proven read-only members."""
        return self._read_only_fields

    def direct_membership_expectation(self, row_id: str) -> tuple[str, str] | None:
        return self._membership_by_row.get(row_id)

    def require_direct_membership_scope(self, company_id: int) -> None:
        """Stale or unrelated direct ownership must not reach a native probe."""
        if not self._membership_by_row:
            return
        binding = target_record_binding_hash("res.company", company_id)
        if any(expected != binding for _, expected in self._membership_by_row.values()):
            raise MigrationFoundationError("Scoped company assignment is outside the mapped destination")

    def supporting_identity_rows(
        self, rows: Sequence[ExecutionRow],
    ) -> tuple[ExecutionRow, ...]:
        """Exact unchanged parent identities required by these scoped rows."""
        result: dict[str, ExecutionRow] = {}
        for row in rows:
            for scope in row.business_scope:
                if not isinstance(scope, BusinessReference) or scope not in self._parent_bindings:
                    raise MigrationFoundationError("Company matching-scope parent binding changed")
                parent = self._parent_bindings[scope]
                result[parent.row_id] = parent
        return tuple(result[row_id] for row_id in sorted(result))

    @property
    def datasets(self) -> tuple[ExecutionDataset, ...]:
        return self.schedule.datasets

    @property
    def rows(self) -> tuple[ExecutionRow, ...]:
        return self.schedule.rows

    @property
    def relationship_plan(self) -> RelationshipPlan:
        return self.schedule.relationship_plan

    @property
    def root_hash(self) -> str:
        return self.schedule.root_hash

    @property
    def semantic_hash(self) -> str:
        """Commit the real compiled bytes and group authority, not ordinary staging IDs."""
        return content_hash(
            {
                "contract_version": 1,
                "kind": "COMPANY_CHILD_NATIVE_PLAN",
                "child": asdict(self.child),
                "compiled_plan_hash": self.compiled_plan_hash,
                "mask_hash": self.mask_hash,
                "target_setup_hash": self.target_setup_hash,
                "group_approval_hash": self.group_approval_hash,
                "group_draft_hash": self.group_draft_hash,
                "credential_binding_hash": self.credential_binding_hash,
                "target_generation_hash": self.target_generation_hash,
                "read_identity": asdict(self.read_identity),
                "row_root_hash": self.root_hash,
                "dataset_hash": content_hash([asdict(item) for item in self.datasets]),
                "relationship_plan_hash": self.relationship_plan.root_hash,
            }
        )

    @property
    def update_count(self) -> int:
        return sum(row.disposition == "UPDATE" for row in self.rows)


def require_current_company_direct_memberships(
    plan: CompanyChildNativePlan,
    rows: Sequence[ExecutionRow],
    identity_cache: Mapping[str, int],
    reader: OdooReadbackReader,
) -> bool:
    """Independently read exact declared assignments; infer no global coverage."""
    grouped: dict[tuple[str, str], dict[int, str]] = {}
    for row in rows:
        expectation = plan.direct_membership_expectation(row.row_id)
        if expectation is None:
            continue
        field_name, binding = expectation
        identifier = identity_cache.get(identity_cache_key(row))
        if type(identifier) is not int or identifier <= 0:
            raise MigrationConflictError("Scoped company assignment target is unavailable")
        owners = grouped.setdefault((row.target_model, field_name), {})
        if identifier in owners:
            raise MigrationConflictError("Scoped company assignment target is ambiguous")
        owners[identifier] = binding
    if not grouped:
        return False
    if (
        reader.target_hash != plan.read_identity.target_hash
        or reader.scope_hash != plan.native_scope_hash
    ):
        raise MigrationConflictError("Scoped company assignment reader changed")
    try:
        for (model, field_name), owners in sorted(grouped.items()):
            identifiers = tuple(sorted(owners))
            for start in range(0, len(identifiers), MAX_READBACK_RECORD_IDS):
                page = identifiers[start:start + MAX_READBACK_RECORD_IDS]
                records = reader.read_ids(model, page, (field_name,))
                if len(records) != len(page) or {record.odoo_id for record in records} != set(page):
                    raise MigrationConflictError("Scoped company assignment read is incomplete")
                for record in records:
                    members = decode_odoo_capture_relationship(
                        "many2one", record.values[field_name], maximum_members=1,
                    )
                    if (
                        len(members) != 1
                        or target_record_binding_hash("res.company", members[0]) != owners[record.odoo_id]
                    ):
                        raise MigrationConflictError("The exact direct company assignment changed")
    except MigrationConflictError:
        raise
    except (OdooReadbackError, OdooSourceCaptureError, KeyError, ValueError) as error:
        raise MigrationConflictError("The exact direct company assignment could not be verified") from error
    return True


def _mapping(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError("mapping")
    return value


def _read_identity(value: object) -> OdooReadIdentity:
    raw = _mapping(value)
    identity = OdooReadIdentity(
        **{**raw, "readable_models": tuple(raw["readable_models"])}
    )
    if canonical_json(asdict(identity)) != canonical_json(raw):
        raise ValueError("read identity")
    return identity


def restore_company_child_native_plan(
    *,
    draft: CompanyGroupDraftRevision,
    approval: CompanyGroupApprovalReceipt,
    compilation: CompanyCompiledDraftReceipt,
    child: CompanyGroupChildDraft,
    reference: CompanyCompiledChildReference,
    raw_plan: Mapping[str, object],
    context: Mapping[str, object],
) -> CompanyChildNativePlan:
    """Decode only the authenticated child artifact and exact checked read context."""
    try:
        approval.preflight.request.require_draft(draft, compilation)
        request = compilation.request
        if (
            approval.preflight.request.compilation_hash != compilation.content_hash
            or content_hash(raw_plan) != reference.plan_hash
            or type(raw_plan["contract_version"]) is not int
            or raw_plan["contract_version"] not in (1, 2)
            or raw_plan["state"] != "DRAFT"
            or canonical_json(raw_plan["child"]) != canonical_json(asdict(child))
            or raw_plan["child_receipt_hash"] != request.child_receipt.content_hash
            or raw_plan["review_hash"] != request.review_hash
            or raw_plan["ownership_hash"] != request.ownership_hash
            or raw_plan["mask_hash"] != reference.mask_hash
            or raw_plan["target_setup_hash"] != reference.target_setup_hash
            or reference.unresolved_rows
            or raw_plan["uncompiled"]
            or context["source_context_hash"] != child.projection.source_context_hash
            or context["plan_hash"] != child.projection.match_plan_hash
        ):
            raise ValueError("authority")
        datasets = raw_plan["datasets"]
        rows = raw_plan["rows"]
        if (
            not isinstance(datasets, list)
            or not isinstance(rows, list)
            or len(rows) != reference.compiled_rows
        ):
            raise ValueError("coverage")
        read = _read_identity(context["read_identity"])
        authority = draft.request.authority
        if (
            read.target_hash != authority.destination_target_hash
            or read.principal_hash != authority.destination_read_principal_hash
        ):
            raise ValueError("read identity")
        schedule = restore_company_compiled_schedule(raw_plan)
        memberships = restore_company_scoped_memberships(raw_plan, schedule)
        return CompanyChildNativePlan(
            child,
            reference.plan_hash,
            reference.mask_hash,
            reference.target_setup_hash,
            approval.content_hash,
            draft.content_hash,
            authority.destination_credential_binding_hash,
            authority.destination_generation_hash,
            read,
            schedule,
            memberships,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise MigrationFoundationError(
            "Protected company native dispatch evidence is invalid"
        ) from error
