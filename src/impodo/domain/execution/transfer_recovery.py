"""Value-free evidence for a replacement-key check and explicit confirmation.

A check never replaces an approved snapshot or authorizes resuming a write.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

from impodo.domain.project.foundation import (
    require_aware,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import content_hash


@dataclass(frozen=True, slots=True, repr=False)
class TransferRecoveryReview:
    """Bind a new credential probe and recovery check to one interrupted run."""

    workspace_id: str
    workspace_revision: int
    execution_run_id: str
    snapshot_hash: str
    snapshot_root_hash: str
    preflight_hash: str
    approval_hash: str
    journal_hash: str
    database_binding_hash: str
    database_generation_hash: str
    original_credential_binding_hash: str
    proposed_credential_binding_hash: str
    target_hash: str
    read_principal_hash: str
    read_permission_hash: str
    write_permission_hash: str
    context_hash: str
    api_scope_hash: str
    actor_hash: str
    observed_metadata_hash: str
    metadata_contract_hash: str
    recovery_hash: str
    readback_contract_hash: str
    recovery_decision_hash: str
    confirmed_count: int
    waiting_count: int
    checked_at: datetime

    def __post_init__(self) -> None:
        require_uuid(self.workspace_id, "workspace_id")
        require_uuid(self.execution_run_id, "execution_run_id")
        require_revision(self.workspace_revision)
        for value in (
            self.snapshot_hash,
            self.snapshot_root_hash,
            self.preflight_hash,
            self.approval_hash,
            self.journal_hash,
            self.database_binding_hash,
            self.database_generation_hash,
            self.original_credential_binding_hash,
            self.proposed_credential_binding_hash,
            self.target_hash,
            self.read_principal_hash,
            self.read_permission_hash,
            self.write_permission_hash,
            self.context_hash,
            self.api_scope_hash,
            self.actor_hash,
            self.observed_metadata_hash,
            self.metadata_contract_hash,
            self.recovery_hash,
            self.readback_contract_hash,
            self.recovery_decision_hash,
        ):
            require_hash(value, "transfer_recovery_review_hash")
        require_aware(self.checked_at, "checked_at")
        if (
            self.original_credential_binding_hash
            == self.proposed_credential_binding_hash
            or any(
                type(count) is not int or count < 0
                for count in (
                    self.confirmed_count,
                    self.waiting_count,
                )
            )
            or not (self.confirmed_count or self.waiting_count)
        ):
            raise ValueError("Transfer recovery review evidence is incomplete")

    def __repr__(self) -> str:
        return "<TransferRecoveryReview protected>"

    @property
    def content_hash(self) -> str:
        """Identify the check without exposing credentials or business values."""
        return content_hash({"contract_version": 1, **asdict(self)})

    @property
    def authority_hash(self) -> str:
        """Bind the current local authority without exposing its evidence."""
        return content_hash(
            (
                self.workspace_id,
                self.workspace_revision,
                self.execution_run_id,
                self.snapshot_hash,
                self.snapshot_root_hash,
                self.preflight_hash,
                self.approval_hash,
                self.journal_hash,
                self.database_binding_hash,
                self.database_generation_hash,
                self.original_credential_binding_hash,
                self.proposed_credential_binding_hash,
                self.actor_hash,
            )
        )

    @property
    def authorizes_resume(self) -> bool:
        """A read-only check is not an explicit recovery approval."""
        return False


@dataclass(frozen=True, slots=True, repr=False)
class TransferRecoveryConfirmation:
    """Bind explicit operator confirmation to its freshly repeated check."""

    check_id: str
    checked_receipt_hash: str
    review: TransferRecoveryReview

    def __post_init__(self) -> None:
        require_uuid(self.check_id, "check_id")
        require_hash(self.checked_receipt_hash, "checked_receipt_hash")

    @property
    def content_hash(self) -> str:
        """Identify both the acknowledged receipt and the fresh observation."""
        return content_hash(
            ("transfer-recovery-confirmation-v1", self.check_id,
             self.checked_receipt_hash, self.review.content_hash)
        )
