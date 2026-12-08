"""Keep Odoo read and write credentials role- and target-bound.

The vault stores one versioned envelope per exact project/target/role.  The
random binding ID lets durable read evidence identify a credential generation
without persisting a secret or secret-derived verifier.  It is deliberately a
credential binding, not a claim about the authenticated Odoo user; a principal
probe remains a separate contract.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from impodo.application.shared.secrets import SecretStore, SecretStoreError
from impodo.domain.shared.access import Actor
from impodo.domain.shared.models import target_identity_hash
from impodo.domain.workspace.workbench import WorkspaceState, WorkspaceStateService

from ..domain.serialization import content_hash


class TargetCredentialRole(StrEnum):
    """Separate Odoo capabilities that must never fall back to each other."""

    READ = "READ"
    WRITE = "WRITE"
    # Keep the persisted value stable while naming its complete Odoo-to-Odoo
    # responsibility. This is one credential: read for match/preflight, then
    # write only after the later load authorization boundary.
    DESTINATION_TRANSFER = "DESTINATION_READ"
    DESTINATION_READ = "DESTINATION_READ"  # storage-compatible enum alias


class TargetCredentialRemovalReason(StrEnum):
    """Governed reasons for removing role-qualified target credentials."""

    TARGET_CHANGED = "TARGET_CHANGED"
    PROJECT_DELETED = "PROJECT_DELETED"
    RECIPE_DELETED = "RECIPE_DELETED"
    USER_REQUESTED = "USER_REQUESTED"


class TargetCredentialAvailability(StrEnum):
    """Safe presentation state for one role-qualified vault entry."""

    MISSING = "MISSING"
    SESSION = "SESSION"
    PERSISTENT = "PERSISTENT"
    UNAVAILABLE = "UNAVAILABLE"


TARGET_CREDENTIAL_CONTRACT_VERSION = 2


@dataclass(frozen=True, slots=True)
class TargetCredential:
    """Return one vault secret with its safe evidence binding."""

    secret: str
    binding_hash: str
    replaced: bool = field(default=False, compare=False)
    persistent: bool = field(default=False, compare=False)


@dataclass(frozen=True, slots=True)
class PreparedTargetCredential:
    """One uncommitted credential generation for identity-first validation."""

    credential_id: str
    expected_current: str | None = field(repr=False)
    encoded: str = field(repr=False)
    credential: TargetCredential = field(repr=False)


@dataclass(frozen=True, slots=True)
class TargetCredentialStatus:
    """Expose credential availability without exposing the stored secret."""

    availability: TargetCredentialAvailability
    binding_hash: str | None = field(default=None, repr=False)
    support_error: str | None = field(default=None, repr=False)

    @property
    def available(self) -> bool:
        """Whether Impodo can use the credential in this process."""

        return self.availability in {
            TargetCredentialAvailability.SESSION,
            TargetCredentialAvailability.PERSISTENT,
        }

    @property
    def label(self) -> str:
        """Return a short non-secret status label."""

        labels = {
            TargetCredentialAvailability.MISSING: "Not available",
            TargetCredentialAvailability.SESSION: "Available this session",
            TargetCredentialAvailability.PERSISTENT: "Saved on this computer",
            TargetCredentialAvailability.UNAVAILABLE: "Could not be accessed",
        }
        return labels[self.availability]

    @property
    def guidance(self) -> str:
        """Explain retention and the next action in business language."""

        guidance = {
            TargetCredentialAvailability.MISSING: (
                "Enter the read-only key before Impodo checks Odoo data."
            ),
            TargetCredentialAvailability.SESSION: (
                "Impodo will forget this key when Impodo closes."
            ),
            TargetCredentialAvailability.PERSISTENT: (
                "This key will remain available after Impodo closes."
            ),
            TargetCredentialAvailability.UNAVAILABLE: (
                "Enter the read-only key again or review this computer's secure "
                "credential storage."
            ),
        }
        return guidance[self.availability]


@dataclass(frozen=True, slots=True)
class TargetCredentialRemovalReceipt:
    """Non-secret proof that one present vault generation was removed."""

    role: TargetCredentialRole
    reason: TargetCredentialRemovalReason
    connection_target_hash: str
    credential_binding_hash: str | None
    storage_class: str
    removed_at: datetime
    receipt_hash: str


def target_read_credential_id(workspace_state: WorkspaceState) -> str:
    """Return the opaque vault ID for read-only Odoo access."""

    return _target_credential_id(workspace_state, TargetCredentialRole.READ)


def target_write_credential_id(workspace_state: WorkspaceState) -> str:
    """Return the opaque vault ID for Odoo write and read-back access."""

    return _target_credential_id(workspace_state, TargetCredentialRole.WRITE)


def destination_transfer_credential_id(workspace_state: WorkspaceState) -> str:
    """Return the opaque vault ID for the separate transfer destination."""

    return _target_credential_id(
        workspace_state,
        TargetCredentialRole.DESTINATION_TRANSFER,
    )


def destination_read_credential_id(workspace_state: WorkspaceState) -> str:
    """Return the legacy-named alias for the destination transfer vault ID."""

    return destination_transfer_credential_id(workspace_state)


def store_target_credential(
    store: SecretStore,
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
    secret: str,
    *,
    persistent: bool,
) -> TargetCredential:
    """Replace one exact role binding with a new random generation."""

    prepared = prepare_target_credential(
        store,
        workspace_state,
        role,
        secret,
        persistent=persistent,
    )
    return commit_target_credential(store, prepared)


def prepare_target_credential(
    store: SecretStore,
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
    secret: str,
    *,
    persistent: bool,
) -> PreparedTargetCredential:
    """Build a credential generation without changing the current vault entry."""

    clean_secret = secret.strip()
    if not clean_secret:
        raise SecretStoreError("API key is empty")
    credential_id = _target_credential_id(workspace_state, role)
    expected_current = store.get(credential_id)
    replaced = expected_current is not None
    binding_id = str(uuid4())
    target_hash = _target_hash(workspace_state, role)
    envelope = json.dumps(
        {
            "contract_version": TARGET_CREDENTIAL_CONTRACT_VERSION,
            "role": role.value,
            "target_hash": target_hash,
            "binding_id": binding_id,
            "storage_class": (
                "OPERATING_SYSTEM_VAULT" if persistent else "SESSION"
            ),
            "secret": clean_secret,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return PreparedTargetCredential(
        credential_id=credential_id,
        expected_current=expected_current,
        encoded=envelope,
        credential=TargetCredential(
            secret=clean_secret,
            binding_hash=_binding_hash(role, target_hash, binding_id),
            replaced=replaced,
            persistent=persistent,
        ),
    )


def commit_target_credential(
    store: SecretStore,
    prepared: PreparedTargetCredential,
) -> TargetCredential:
    """Commit an identity-validated credential generation to its exact role."""

    if store.get(prepared.credential_id) != prepared.expected_current:
        raise SecretStoreError(
            "The Odoo credential changed while the new key was being checked"
        )
    store.set(
        prepared.credential_id,
        prepared.encoded,
        persistent=prepared.credential.persistent,
    )
    return prepared.credential


def get_target_credential(
    store: SecretStore,
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
) -> TargetCredential | None:
    """Load and validate one exact role envelope without cross-role fallback."""

    encoded = store.get(_target_credential_id(workspace_state, role))
    if encoded is None:
        return None
    return _decode_target_credential(encoded, workspace_state, role)


def _decode_target_credential(
    encoded: str,
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
) -> TargetCredential:
    try:
        payload = json.loads(encoded)
        if set(payload) != {
            "binding_id",
            "contract_version",
            "role",
            "secret",
            "storage_class",
            "target_hash",
        }:
            raise ValueError("unexpected credential envelope fields")
        binding_id = str(UUID(str(payload["binding_id"])))
        secret = str(payload["secret"]).strip()
        storage_class = str(payload["storage_class"])
        target_hash = _target_hash(workspace_state, role)
        valid = (
            payload["contract_version"] == TARGET_CREDENTIAL_CONTRACT_VERSION
            and payload["role"] == role.value
            and payload["target_hash"] == target_hash
            and storage_class in {"SESSION", "OPERATING_SYSTEM_VAULT"}
            and bool(secret)
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise SecretStoreError(
            f"Stored Odoo {role.value.lower()} credential is invalid; enter it again"
        ) from error
    if not valid:
        raise SecretStoreError(
            f"Stored Odoo {role.value.lower()} credential does not match this target"
        )
    return TargetCredential(
        secret=secret,
        binding_hash=_binding_hash(role, target_hash, binding_id),
        persistent=storage_class == "OPERATING_SYSTEM_VAULT",
    )


def prepare_transfer_recovery_credential(
    store: SecretStore,
    workspace_state: WorkspaceState,
    *,
    expected_original_binding_hash: str,
    submitted_key: str,
    persistent: bool,
) -> PreparedTargetCredential:
    """Preserve a usable original key and reuse an already checked replacement."""

    role = TargetCredentialRole.DESTINATION_TRANSFER
    credential_id = _target_credential_id(workspace_state, role)
    encoded = store.get(credential_id)
    if encoded is None:
        prepared = prepare_target_credential(
            store, workspace_state, role, submitted_key, persistent=persistent
        )
        if prepared.expected_current is not None:
            raise SecretStoreError("The destination key changed before recovery was checked")
        return prepared
    credential = _decode_target_credential(encoded, workspace_state, role)
    if credential.binding_hash == expected_original_binding_hash:
        raise SecretStoreError(
            "The original transfer key is available; assess and resume with that key"
        )
    if submitted_key.strip() or persistent:
        raise SecretStoreError(
            "A replacement transfer key is available; check that stored key instead"
        )
    return PreparedTargetCredential(credential_id, encoded, encoded, credential)


def rollback_new_transfer_recovery_credential(
    store: SecretStore,
    prepared: PreparedTargetCredential,
) -> None:
    """Undo a failed recovery credential audit without removing a concurrent key."""
    if (
        prepared.expected_current is None
        and store.get(prepared.credential_id) == prepared.encoded
    ):
        store.delete(prepared.credential_id)


def get_target_credential_status(
    store: SecretStore,
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
) -> TargetCredentialStatus:
    """Return a safe status even when the operating-system vault is unavailable."""

    try:
        credential = get_target_credential(store, workspace_state, role)
    except SecretStoreError as error:
        return TargetCredentialStatus(
            TargetCredentialAvailability.UNAVAILABLE,
            support_error=str(error),
        )
    if credential is None:
        return TargetCredentialStatus(TargetCredentialAvailability.MISSING)
    return TargetCredentialStatus(
        (
            TargetCredentialAvailability.PERSISTENT
            if credential.persistent
            else TargetCredentialAvailability.SESSION
        ),
        binding_hash=credential.binding_hash,
    )


def audit_stored_target_credential(
    workspace_states: WorkspaceStateService,
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
    credential: TargetCredential,
    *,
    actor: Actor,
) -> None:
    """Record one successful secret-store mutation using safe evidence only."""

    workspace_states.record_credential_event(
        workspace_state.workspace_id,
        actor=actor,
        role=role.value,
        action="REPLACED" if credential.replaced else "STORED",
        binding_hash=credential.binding_hash,
        persistent=credential.persistent,
    )


def audit_reauthorized_target_credential(
    workspace_states: WorkspaceStateService,
    workspace_state: WorkspaceState,
    credential: TargetCredential,
    *,
    original_binding_hash: str,
    actor: Actor,
) -> None:
    """Record an identity-validated recovery credential without its secret."""

    workspace_states.record_recovery_credential_event(
        workspace_state.workspace_id,
        actor=actor,
        original_binding_hash=original_binding_hash,
        recovery_binding_hash=credential.binding_hash,
        persistent=credential.persistent,
    )


def audit_transfer_recovery_credential(
    workspace_states: WorkspaceStateService,
    workspace_state: WorkspaceState,
    credential: TargetCredential,
    *,
    execution_run_id: str,
    receipt_hash: str,
    original_binding_hash: str,
    actor: Actor,
) -> None:
    """Audit a checked replacement, explicitly without resumed-write authority."""
    workspace_states.record_transfer_recovery_credential_event(
        workspace_state.workspace_id,
        actor=actor,
        execution_run_id=execution_run_id,
        receipt_hash=receipt_hash,
        original_binding_hash=original_binding_hash,
        recovery_binding_hash=credential.binding_hash,
        persistent=credential.persistent,
    )


def delete_target_credentials(
    store: SecretStore,
    workspace_state: WorkspaceState,
    *,
    reason: TargetCredentialRemovalReason,
) -> tuple[TargetCredentialRemovalReceipt, ...]:
    """Delete present role entries and return secret-independent receipts."""

    removed_at = datetime.now(UTC)
    receipts: list[TargetCredentialRemovalReceipt] = []
    for role in TargetCredentialRole:
        receipt = _delete_target_credential(
            store,
            workspace_state,
            role,
            reason=reason,
            removed_at=removed_at,
        )
        if receipt is not None:
            receipts.append(receipt)
    return tuple(receipts)


def delete_target_credential(
    store: SecretStore,
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
    *,
    reason: TargetCredentialRemovalReason,
) -> TargetCredentialRemovalReceipt | None:
    """Delete one role only and return non-secret removal evidence."""

    return _delete_target_credential(
        store,
        workspace_state,
        role,
        reason=reason,
        removed_at=datetime.now(UTC),
    )


def _delete_target_credential(
    store: SecretStore,
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
    *,
    reason: TargetCredentialRemovalReason,
    removed_at: datetime,
) -> TargetCredentialRemovalReceipt | None:
    credential_id = _target_credential_id(workspace_state, role)
    encoded = store.get(credential_id)
    if encoded is None:
        return None
    binding_hash: str | None = None
    storage_class = "UNKNOWN"
    target_hash = _target_hash(workspace_state, role)
    try:
        payload = json.loads(encoded)
        binding_id = str(UUID(str(payload["binding_id"])))
        if (
            set(payload)
            == {
                "binding_id",
                "contract_version",
                "role",
                "secret",
                "storage_class",
                "target_hash",
            }
            and payload["contract_version"]
            == TARGET_CREDENTIAL_CONTRACT_VERSION
            and payload["role"] == role.value
            and payload["target_hash"] == target_hash
            and payload["storage_class"]
            in {"SESSION", "OPERATING_SYSTEM_VAULT"}
        ):
            binding_hash = _binding_hash(role, target_hash, binding_id)
            storage_class = str(payload["storage_class"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        pass
    store.delete(credential_id)
    semantic = {
        "credential_binding_hash": binding_hash,
        "credential_role": role.value,
        "connection_target_hash": target_hash,
        "reason": reason.value,
        "removed_at": removed_at,
        "storage_class": storage_class,
    }
    return TargetCredentialRemovalReceipt(
        role=role,
        reason=reason,
        connection_target_hash=target_hash,
        credential_binding_hash=binding_hash,
        storage_class=storage_class,
        removed_at=removed_at,
        receipt_hash=content_hash(semantic),
    )


def audit_removed_target_credentials(
    workspace_states: WorkspaceStateService,
    workspace_state: WorkspaceState,
    receipts: tuple[TargetCredentialRemovalReceipt, ...],
    *,
    actor: Actor,
) -> None:
    """Persist actor-bound receipts outside the deletable workspace database."""

    for receipt in receipts:
        workspace_states.record_credential_removal_receipt(
            receipt_hash=receipt.receipt_hash,
            workspace_id=workspace_state.workspace_id,
            role=receipt.role.value,
            reason=receipt.reason.value,
            connection_target_hash=receipt.connection_target_hash,
            credential_binding_hash=receipt.credential_binding_hash,
            storage_class=receipt.storage_class,
            removed_at=receipt.removed_at,
            actor=actor,
        )


def local_read_credential_binding_hash(workspace_state: WorkspaceState) -> str:
    """Bind no-key local metadata evidence without claiming user identity."""

    return content_hash(
        {
            "credential_role": TargetCredentialRole.READ.value,
            "kind": "LOCAL_NO_KEY_METADATA",
            "target_hash": _target_hash(
                workspace_state,
                TargetCredentialRole.READ,
            ),
        }
    )


def _target_credential_id(
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
) -> str:
    connection_mode, base_url, database = _target_parts(workspace_state, role)
    target = f"{workspace_state.workspace_id}\x00{role.value}\x00{connection_mode}\x00{base_url}\x00{database}".encode()
    digest = hashlib.sha256(target).hexdigest()[:24]
    return f"{workspace_state.workspace_id}:{role.value.lower()}:{digest}"


def _binding_hash(
    role: TargetCredentialRole,
    target_hash: str,
    binding_id: str,
) -> str:
    return content_hash(
        {
            "credential_role": role.value,
            "target_hash": target_hash,
            "binding_id": binding_id,
        }
    )


def _target_hash(
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
) -> str:
    connection_mode, base_url, database = _target_parts(workspace_state, role)
    return target_identity_hash(
        connection_mode=connection_mode,
        base_url=base_url,
        database=database,
    )


def _target_parts(
    workspace_state: WorkspaceState,
    role: TargetCredentialRole,
) -> tuple[str, str, str]:
    if role is TargetCredentialRole.DESTINATION_TRANSFER:
        return (
            (
                workspace_state.destination_odoo_connection_mode.value
                if workspace_state.destination_odoo_connection_mode is not None
                else ""
            ),
            workspace_state.destination_odoo_base_url,
            workspace_state.destination_odoo_database,
        )
    return (
        (
            workspace_state.odoo_connection_mode.value
            if workspace_state.odoo_connection_mode is not None
            else ""
        ),
        workspace_state.odoo_base_url,
        workspace_state.odoo_database,
    )
