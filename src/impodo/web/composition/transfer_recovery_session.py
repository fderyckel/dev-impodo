"""Compact signed-session evidence for a checked replacement transfer key.

The browser receipt is not write approval. Explicit resume confirmation must
repeat the live evidence check and establish the same current authority.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from uuid import uuid4

from impodo.domain.execution.transfer_recovery import (
    TransferRecoveryConfirmation,
    TransferRecoveryReview,
)
from impodo.domain.project.foundation import require_hash, require_uuid
from impodo.domain.workspace.errors import WorkspaceError

TRANSFER_RECOVERY_SESSION_KEY = "transfer_recovery_key_check"


@dataclass(frozen=True, slots=True)
class TransferRecoveryKeyCheck:
    """Retain only safe digests, scoped identifiers and summary counts."""

    check_id: str
    workspace_id: str
    execution_run_id: str
    authority_hash: str
    receipt_hash: str
    metadata_contract_hash: str
    readback_contract_hash: str
    recovery_decision_hash: str
    confirmed_count: int
    waiting_count: int

    def __post_init__(self) -> None:
        require_uuid(self.check_id, "check_id")
        require_uuid(self.workspace_id, "workspace_id")
        require_uuid(self.execution_run_id, "execution_run_id")
        for value in (
            self.authority_hash,
            self.receipt_hash,
            self.metadata_contract_hash,
            self.readback_contract_hash,
            self.recovery_decision_hash,
        ):
            require_hash(value, "transfer_recovery_check_hash")
        if any(
            type(value) is not int or value < 0
            for value in (self.confirmed_count, self.waiting_count)
        ) or not (self.confirmed_count or self.waiting_count):
            raise ValueError("Transfer recovery check counts are invalid")

    @classmethod
    def from_review(cls, review: TransferRecoveryReview) -> TransferRecoveryKeyCheck:
        """Represent a successfully completed check, but not resume authority."""
        return cls(
            check_id=str(uuid4()),
            workspace_id=review.workspace_id,
            execution_run_id=review.execution_run_id,
            authority_hash=review.authority_hash,
            receipt_hash=review.content_hash,
            metadata_contract_hash=review.metadata_contract_hash,
            readback_contract_hash=review.readback_contract_hash,
            recovery_decision_hash=review.recovery_decision_hash,
            confirmed_count=review.confirmed_count,
            waiting_count=review.waiting_count,
        )

    def session_payload(self) -> dict[str, object]:
        """Persist the exact value-free check in Starlette's signed session."""
        return {"contract_version": 1, **asdict(self)}

    def confirm(self, review: TransferRecoveryReview) -> TransferRecoveryConfirmation:
        """Accept only the same observed contracts, ignoring new observation time."""
        if (
            self.workspace_id != review.workspace_id
            or self.execution_run_id != review.execution_run_id
            or self.authority_hash != review.authority_hash
            or self.metadata_contract_hash != review.metadata_contract_hash
            or self.readback_contract_hash != review.readback_contract_hash
            or self.recovery_decision_hash != review.recovery_decision_hash
            or self.confirmed_count != review.confirmed_count
            or self.waiting_count != review.waiting_count
        ):
            raise WorkspaceError(
                "Recovery evidence changed after the key check; check again before resuming"
            )
        return TransferRecoveryConfirmation(self.check_id, self.receipt_hash, review)

    @classmethod
    def from_session(cls, payload: object) -> TransferRecoveryKeyCheck | None:
        """Reject missing, malformed, or obsolete session evidence."""
        if (
            not isinstance(payload, dict)
            or set(payload)
            != {
                "contract_version",
                "check_id",
                "workspace_id",
                "execution_run_id",
                "authority_hash",
                "receipt_hash",
                "metadata_contract_hash",
                "readback_contract_hash",
                "recovery_decision_hash",
                "confirmed_count",
                "waiting_count",
            }
            or type(payload["contract_version"]) is not int
            or payload["contract_version"] != 1
        ):
            return None
        try:
            return cls(
                check_id=payload["check_id"],
                workspace_id=payload["workspace_id"],
                execution_run_id=payload["execution_run_id"],
                authority_hash=payload["authority_hash"],
                receipt_hash=payload["receipt_hash"],
                metadata_contract_hash=payload["metadata_contract_hash"],
                readback_contract_hash=payload["readback_contract_hash"],
                recovery_decision_hash=payload["recovery_decision_hash"],
                confirmed_count=payload["confirmed_count"],
                waiting_count=payload["waiting_count"],
            )
        except (TypeError, ValueError):
            return None
