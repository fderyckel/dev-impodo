"""Immutable group preflight and consolidated consent, never an ordinary approval.

Only the already-qualified all-existing scalar draft can obtain this evidence.
The shared execution engine must still independently admit any future write.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid5

from impodo.application.data_version.company_group_compiled_contracts import (
    CompanyCompiledDraftReceipt,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftAuthority,
    CompanyGroupDraftOwner,
    CompanyGroupDraftRevision,
)
from impodo.application.data_version.company_group_preflight import (
    CompanyGroupDraftPreflight,
)
from impodo.domain.cutover.approvals import ApprovalEvidence
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    require_aware,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import ActorIdentity, Capability

# Measure from reservation (the earliest possible destination observation),
# not when the last company finished. Consent is never a remote-state lease.
GROUP_PREFLIGHT_MAX_AGE = timedelta(minutes=15)


@dataclass(frozen=True, slots=True)
class CompanyGroupPreflightRequest:
    """One exact attempt over a current compiled group, with a monotonic sequence."""

    operation_id: str
    owner: CompanyGroupDraftOwner
    draft_revision: int
    draft_hash: str
    compilation_hash: str
    mapping_hash: str
    authority: CompanyGroupDraftAuthority
    context_hashes: tuple[str, ...]
    sequence: int

    def __post_init__(self) -> None:
        require_uuid(self.operation_id, "preflight_operation_id")
        require_revision(self.draft_revision, "group_draft_revision")
        require_revision(self.sequence, "group_preflight_sequence")
        for value in (self.draft_hash, self.compilation_hash, self.mapping_hash):
            require_hash(value, "group_preflight_evidence_hash")
        if not self.context_hashes or len(set(self.context_hashes)) != len(
            self.context_hashes
        ):
            raise MigrationFoundationError(
                "Company preflight context coverage is invalid"
            )
        for value in self.context_hashes:
            require_hash(value, "group_preflight_context_hash")

    @classmethod
    def from_draft(
        cls,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
        *,
        operation_id: str,
        sequence: int,
    ) -> CompanyGroupPreflightRequest:
        compilation.request.require_draft(draft)
        request = draft.request
        return cls(
            operation_id,
            request.owner,
            draft.revision,
            draft.content_hash,
            compilation.content_hash,
            request.mapping_hash,
            request.authority,
            tuple(context for context, _ in request.context_plan_hashes),
            sequence,
        )

    def require_draft(
        self, draft: CompanyGroupDraftRevision, compilation: CompanyCompiledDraftReceipt
    ) -> None:
        if self != self.from_draft(
            draft, compilation, operation_id=self.operation_id, sequence=self.sequence
        ):
            raise MigrationConflictError(
                "Company preflight DRAFT or compilation changed"
            )

    def to_dict(self) -> dict[str, object]:
        return {"contract_version": 1, **asdict(self)}

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict())

    @classmethod
    def from_dict(cls, value: object) -> CompanyGroupPreflightRequest:
        try:
            if not isinstance(value, dict):
                raise TypeError("mapping")
            result = cls(
                operation_id=value["operation_id"],
                owner=CompanyGroupDraftOwner(**value["owner"]),
                draft_revision=value["draft_revision"],
                draft_hash=value["draft_hash"],
                compilation_hash=value["compilation_hash"],
                mapping_hash=value["mapping_hash"],
                authority=CompanyGroupDraftAuthority(**value["authority"]),
                context_hashes=tuple(value["context_hashes"]),
                sequence=value["sequence"],
            )
            if canonical_json(result.to_dict()) != canonical_json(value):
                raise ValueError("shape")
            return result
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationFoundationError(
                "Stored group preflight request is invalid"
            ) from error


@dataclass(frozen=True, slots=True)
class CompanyGroupPreflightReceipt:
    """Committed check with exact context coverage; blockers are retained, not approved."""

    request: CompanyGroupPreflightRequest
    report: CompanyGroupDraftPreflight
    started_at: datetime

    def __post_init__(self) -> None:
        report, request = self.report, self.request
        require_aware(self.started_at, "preflight_started_at")
        require_aware(report.checked_at, "preflight_checked_at")
        context_hashes = tuple(
            context for context, _ in report.fresh_context_plan_hashes
        )
        if (
            (report.draft_hash, report.compilation_hash, report.mapping_hash)
            != (request.draft_hash, request.compilation_hash, request.mapping_hash)
            or report.checked_at < self.started_at
            or context_hashes not in ((), request.context_hashes)
            or (not report.blockers and not report.no_drift)
            or (
                report.no_drift
                and not (report.fresh_review_hash and report.fresh_ownership_hash)
            )
            or report.blockers != tuple(sorted(set(report.blockers)))
            or any(not item or len(item) > 200 for item in report.blockers)
        ):
            raise MigrationFoundationError(
                "Company preflight report binding is invalid"
            )
        for _, plan_hash in report.fresh_context_plan_hashes:
            require_hash(plan_hash, "fresh_group_context_plan_hash")
        for value in (report.fresh_review_hash, report.fresh_ownership_hash):
            if value is not None:
                require_hash(value, "fresh_group_preflight_hash")

    @property
    def expires_at(self) -> datetime:
        return self.started_at + GROUP_PREFLIGHT_MAX_AGE

    def require_fresh(self, *, at: datetime) -> None:
        require_aware(at, "current_time")
        if (
            not self.report.no_drift
            or not self.report.checked_at <= at < self.expires_at
        ):
            raise MigrationConflictError(
                "A complete current company preflight without blockers is required; check again"
            )

    def to_dict(self) -> dict[str, object]:
        return {
            "contract_version": 1,
            "request": self.request.to_dict(),
            "report": asdict(self.report),
            "started_at": self.started_at.isoformat(),
        }

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict())

    @property
    def approval_operation_id(self) -> str:
        return str(uuid5(UUID(self.request.operation_id), "company-group-approval"))

    @classmethod
    def from_dict(cls, value: object) -> CompanyGroupPreflightReceipt:
        try:
            if not isinstance(value, dict) or not isinstance(value["report"], dict):
                raise TypeError("mapping")
            report = value["report"]
            result = cls(
                CompanyGroupPreflightRequest.from_dict(value["request"]),
                CompanyGroupDraftPreflight(
                    draft_hash=report["draft_hash"],
                    compilation_hash=report["compilation_hash"],
                    mapping_hash=report["mapping_hash"],
                    fresh_context_plan_hashes=tuple(
                        tuple(item) for item in report["fresh_context_plan_hashes"]
                    ),
                    fresh_review_hash=report["fresh_review_hash"],
                    fresh_ownership_hash=report["fresh_ownership_hash"],
                    blockers=tuple(report["blockers"]),
                    checked_at=datetime.fromisoformat(report["checked_at"]),
                    checked_by=ActorIdentity(**report["checked_by"]),
                ),
                datetime.fromisoformat(value["started_at"]),
            )
            if canonical_json(result.to_dict()) != canonical_json(value):
                raise ValueError("shape")
            return result
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationFoundationError(
                "Stored group preflight receipt is invalid"
            ) from error


@dataclass(frozen=True, slots=True)
class CompanyGroupApprovalReceipt:
    """Explicit consolidated consent to one exact, non-executable checked draft."""

    operation_id: str
    preflight: CompanyGroupPreflightReceipt
    evidence: ApprovalEvidence

    def __post_init__(self) -> None:
        require_uuid(self.operation_id, "group_approval_operation_id")
        if (
            self.operation_id != self.preflight.approval_operation_id
            or self.evidence.capability is not Capability.EXPORT_PLAN_APPROVE
            or self.evidence.reason
        ):
            raise MigrationFoundationError("Company group approval scope is invalid")
        self.preflight.require_fresh(at=self.evidence.approved_at)

    def to_dict(self) -> dict[str, object]:
        return {
            "contract_version": 1,
            "operation_id": self.operation_id,
            "preflight": self.preflight.to_dict(),
            "evidence": self.evidence.to_portable_dict(),
        }

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict())

    @classmethod
    def from_dict(cls, value: object) -> CompanyGroupApprovalReceipt:
        try:
            if not isinstance(value, dict):
                raise TypeError("mapping")
            result = cls(
                value["operation_id"],
                CompanyGroupPreflightReceipt.from_dict(value["preflight"]),
                ApprovalEvidence.from_dict(value["evidence"]),
            )
            if canonical_json(result.to_dict()) != canonical_json(value):
                raise ValueError("shape")
            return result
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationFoundationError(
                "Stored group approval receipt is invalid"
            ) from error
