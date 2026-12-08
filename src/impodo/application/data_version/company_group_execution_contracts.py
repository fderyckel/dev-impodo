"""Group-native dispatch claims, separate from ordinary transfer approval."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from uuid import UUID, uuid5

from impodo.application.data_version.company_group_approval_contracts import (
    CompanyGroupApprovalReceipt,
)
from impodo.application.data_version.company_group_compiled_contracts import (
    CompanyCompiledDraftReceipt,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_hash,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash


@dataclass(frozen=True, slots=True)
class CompanyChildExecutionClaim:
    """Value-free claim for exactly one original child journal and native scope."""

    workspace_id: str
    migration_run_id: str
    execution_run_id: str
    plan_hash: str
    compiled_plan_hash: str
    root_hash: str
    scope_hash: str
    mask_hash: str
    target_setup_hash: str
    write_principal_hash: str
    write_permission_hash: str
    write_context_hash: str
    identity_crosswalk_hash: str
    row_attempts_hash: str
    update_count: int

    def __post_init__(self) -> None:
        for name in ("workspace_id", "migration_run_id", "execution_run_id"):
            require_uuid(getattr(self, name), name)
        for name in self.__dataclass_fields__:
            if name.endswith("_hash") and (
                self.update_count or not name.startswith("write_")
            ):
                require_hash(getattr(self, name), name)
        if (
            type(self.update_count) is not int
            or self.update_count < 0
            or (
                not self.update_count
                and any(
                    getattr(self, name)
                    for name in (
                        "write_principal_hash",
                        "write_permission_hash",
                        "write_context_hash",
                    )
                )
            )
        ):
            raise MigrationFoundationError(
                "Company execution child update coverage is invalid"
            )


@dataclass(frozen=True, slots=True)
class CompanyGroupExecutionRequest:
    """One immutable group execution intent; no credential or record values."""

    operation_id: str
    approval: CompanyGroupApprovalReceipt
    children: tuple[CompanyChildExecutionClaim, ...]

    def __post_init__(self) -> None:
        if (
            self.operation_id != self.operation_id_for(self.approval)
            or not self.children
            or not any(child.update_count for child in self.children)
            or len({child.workspace_id for child in self.children})
            != len(self.children)
            or any(
                child.execution_run_id
                != self.child_run_id(self.operation_id, child.workspace_id)
                for child in self.children
            )
        ):
            raise MigrationFoundationError("Company execution ownership is invalid")

    @staticmethod
    def operation_id_for(approval: CompanyGroupApprovalReceipt) -> str:
        request = approval.preflight.request
        return str(
            uuid5(
                UUID(request.owner.group_id),
                f"native-execution:{request.draft_revision}",
            )
        )

    @staticmethod
    def child_run_id(operation_id: str, workspace_id: str) -> str:
        return str(uuid5(UUID(operation_id), workspace_id))

    def require_compilation(
        self, draft: CompanyGroupDraftRevision, compilation: CompanyCompiledDraftReceipt
    ) -> None:
        self.approval.preflight.request.require_draft(draft, compilation)
        references = dict(
            zip(
                (
                    child.workspace_id
                    for child in compilation.request.child_receipt.children
                ),
                compilation.request.children,
                strict=True,
            )
        )
        roots = {
            child.workspace_id: child
            for child in compilation.request.child_receipt.children
        }
        if tuple(child.workspace_id for child in self.children) != tuple(
            references
        ) or any(
            child.migration_run_id != roots[child.workspace_id].migration_run_id
            or child.compiled_plan_hash != references[child.workspace_id].plan_hash
            or child.mask_hash != references[child.workspace_id].mask_hash
            or child.target_setup_hash
            != references[child.workspace_id].target_setup_hash
            or references[child.workspace_id].unresolved_rows
            or child.update_count > references[child.workspace_id].compiled_rows
            for child in self.children
        ):
            raise MigrationFoundationError("Company execution child claims changed")

    def to_dict(self) -> dict[str, object]:
        return {
            "contract_version": 1,
            "operation_id": self.operation_id,
            "approval": self.approval.to_dict(),
            "children": [asdict(child) for child in self.children],
        }

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict())

    @classmethod
    def from_dict(cls, value: object) -> CompanyGroupExecutionRequest:
        try:
            if not isinstance(value, dict):
                raise TypeError("mapping")
            request = cls(
                value["operation_id"],
                CompanyGroupApprovalReceipt.from_dict(value["approval"]),
                tuple(
                    CompanyChildExecutionClaim(**child) for child in value["children"]
                ),
            )
            if canonical_json(request.to_dict()) != canonical_json(value):
                raise ValueError("shape")
            return request
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationFoundationError(
                "Stored company execution claim changed"
            ) from error
