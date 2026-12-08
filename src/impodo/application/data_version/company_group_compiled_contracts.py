"""Value-free publication contract for protected company child DRAFT plans."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from uuid import UUID, uuid5

from impodo.application.data_version.company_group_child_contracts import (
    CompanyGroupChildDraftReceipt,
)
from impodo.application.data_version.company_group_child_plan import (
    CompanyGroupCompiledDrafts,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftArtifactReference,
    CompanyGroupDraftRevision,
)
from impodo.domain.project.foundation import MigrationFoundationError, require_hash
from impodo.domain.serialization import canonical_json, content_hash


@dataclass(frozen=True, slots=True)
class CompanyCompiledChildReference:
    """Exact compiled and unresolved coverage under one real child target setup."""

    plan_hash: str
    target_setup_hash: str
    mask_hash: str
    compiled_rows: int
    unresolved_rows: int

    def __post_init__(self) -> None:
        for value in (self.plan_hash, self.target_setup_hash, self.mask_hash):
            require_hash(value, "company_child_compilation_hash")
        if any(
            type(value) is not int or value < 0
            for value in (
                self.compiled_rows,
                self.unresolved_rows,
            )
        ):
            raise MigrationFoundationError("Company child compiled coverage is invalid")


@dataclass(frozen=True, slots=True)
class CompanyCompiledDraftRequest:
    """One deterministically named, immutable publication per group revision."""

    child_receipt: CompanyGroupChildDraftReceipt
    review_hash: str
    ownership_hash: str
    children: tuple[CompanyCompiledChildReference, ...]

    def __post_init__(self) -> None:
        require_hash(self.review_hash, "group_review_hash")
        require_hash(self.ownership_hash, "group_ownership_hash")
        if len(self.children) != len(self.child_receipt.children) or any(
            child.compiled_rows + child.unresolved_rows
            != sum(dataset[3] for dataset in receipt.projection.datasets)
            for child, receipt in zip(
                self.children, self.child_receipt.children, strict=True
            )
        ):
            raise MigrationFoundationError("Company child compiled coverage changed")

    @property
    def operation_id(self) -> str:
        request = self.child_receipt.request
        return str(
            uuid5(UUID(request.group_id), f"compiled-draft:{request.draft_revision}")
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "contract_version": 1,
            "child_receipt": self.child_receipt.to_dict(),
            "review_hash": self.review_hash,
            "ownership_hash": self.ownership_hash,
            "children": [asdict(item) for item in self.children],
        }

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict())

    def require_draft(self, draft: CompanyGroupDraftRevision) -> None:
        request = self.child_receipt.request
        if (
            request.group_id != draft.request.owner.group_id
            or request.project_id != draft.request.owner.project_id
            or request.data_version_id != draft.request.owner.data_version_id
            or request.draft_revision != draft.revision
            or request.draft_hash != draft.content_hash
            or self.review_hash != draft.request.review_hash
            or self.ownership_hash != draft.request.ownership_hash
        ):
            raise MigrationFoundationError("Company compiled DRAFT review changed")

    @classmethod
    def from_compilation(
        cls, compiled: CompanyGroupCompiledDrafts
    ) -> CompanyCompiledDraftRequest:
        inputs = compiled.inputs
        references = []
        for plan, target in zip(compiled.plans, inputs.target_contexts, strict=True):
            if (
                plan.review_hash != inputs.mask_candidate.group_review_hash
                or plan.ownership_hash != inputs.mask_candidate.operation_ownership_hash
                or plan.mask_hash != inputs.mask_candidate.content_hash
                or plan.target_setup_hash != content_hash(asdict(target.setup))
            ):
                raise MigrationFoundationError(
                    "Company child compiled bindings changed"
                )
            references.append(
                CompanyCompiledChildReference(
                    plan.content_hash,
                    plan.target_setup_hash,
                    plan.mask_hash,
                    len(plan.rows),
                    len(plan.uncompiled),
                )
            )
        return cls(
            inputs.receipt,
            inputs.mask_candidate.group_review_hash,
            inputs.mask_candidate.operation_ownership_hash,
            tuple(references),
        )

    @classmethod
    def from_dict(cls, value: object) -> CompanyCompiledDraftRequest:
        try:
            if not isinstance(value, dict):
                raise TypeError("mapping")
            result = cls(
                CompanyGroupChildDraftReceipt.from_dict(value["child_receipt"]),
                value["review_hash"],
                value["ownership_hash"],
                tuple(
                    CompanyCompiledChildReference(**item) for item in value["children"]
                ),
            )
            if canonical_json(result.to_dict()) != canonical_json(value):
                raise ValueError("shape")
            return result
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationFoundationError(
                "Stored company compiled DRAFT request is invalid"
            ) from error


@dataclass(frozen=True, slots=True)
class CompanyCompiledDraftReceipt:
    """Durable DRAFT receipt; no snapshot, preflight or native authorization."""

    request: CompanyCompiledDraftRequest
    artifacts: tuple[CompanyGroupDraftArtifactReference, ...]

    def __post_init__(self) -> None:
        if (
            len(self.artifacts) != len(self.request.children)
            or len({item.artifact_id for item in self.artifacts}) != len(self.artifacts)
            or tuple(item.logical_hash for item in self.artifacts)
            != tuple(item.plan_hash for item in self.request.children)
        ):
            raise MigrationFoundationError("Company compiled DRAFT artifacts changed")

    def to_dict(self) -> dict[str, object]:
        return {
            "contract_version": 1,
            "request": self.request.to_dict(),
            "artifacts": [asdict(item) for item in self.artifacts],
        }

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict())

    @classmethod
    def from_dict(cls, value: object) -> CompanyCompiledDraftReceipt:
        try:
            if not isinstance(value, dict):
                raise TypeError("mapping")
            result = cls(
                CompanyCompiledDraftRequest.from_dict(value["request"]),
                tuple(
                    CompanyGroupDraftArtifactReference(**item)
                    for item in value["artifacts"]
                ),
            )
            if canonical_json(result.to_dict()) != canonical_json(value):
                raise ValueError("shape")
            return result
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationFoundationError(
                "Stored company compiled DRAFT receipt is invalid"
            ) from error
