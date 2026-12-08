"""Run a read-only transfer recovery check with a proposed replacement key.

A probe alone never changes the credential. The explicit browser check may
store a checked replacement for a missing key, but never changes the original
approval or journal, or constructs a writer.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from impodo.application.workspace.execution.transfer_recovery_review import (
    build_transfer_recovery_review,
    require_interrupted_transfer,
    require_recovery_identity,
    require_transfer_recovery_metadata,
    transfer_recovery_authority_hash,
)
from impodo.domain.execution.models import ExecutionRun
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution.transfer_recovery import (
    TransferRecoveryConfirmation,
    TransferRecoveryReview,
)
from impodo.domain.execution_snapshot import ExecutionSnapshot
from impodo.domain.odoo.contracts import (
    MetadataRequest,
    MetadataSnapshot,
    RecordSnapshot,
)
from impodo.domain.reconciliation import ReconciliationRun
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.shared.models import OdooReadIdentity, OdooWriteIdentity
from impodo.domain.workspace.contracts import OdooSchemaCatalog
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import (
    WorkspaceState,
    transfer_destination_workspace,
)
from impodo.web.context import WebContext
from impodo.web.target_credentials import (
    PreparedTargetCredential,
    TargetCredential,
    TargetCredentialRole,
    audit_transfer_recovery_credential,
    commit_target_credential,
    prepare_target_credential,
    prepare_transfer_recovery_credential,
    rollback_new_transfer_recovery_credential,
)

from .page_reads import run_local_operation_sync
from .transfer_protected_values import protected_transfer_create_values
from .transfer_recovery_session import TransferRecoveryKeyCheck


@dataclass(frozen=True, slots=True, repr=False)
class _RecoveryCheckInputs:
    workspace: WorkspaceState
    source_schema: OdooSchemaCatalog
    snapshot: ExecutionSnapshot
    run: ExecutionRun


@dataclass(frozen=True, slots=True, repr=False)
class _RecoveryObservation:
    read_identity: OdooReadIdentity
    write_identity: OdooWriteIdentity
    metadata: MetadataSnapshot
    recovery: ReconciliationRun


@dataclass(frozen=True, slots=True, repr=False)
class ConfirmedTransferRecovery:
    """The worker's exact confirmed recovery and protected inputs."""

    workspace: WorkspaceState
    snapshot: ExecutionSnapshot
    run: ExecutionRun
    prepared: PreparedTargetCredential
    values: dict[str, object]
    read_identity: OdooReadIdentity
    write_identity: OdooWriteIdentity
    recovery: ReconciliationRun
    confirmation: TransferRecoveryConfirmation

    def require_current_key(self, context: WebContext, *, actor: Actor) -> None:
        """Fence the exact stored key and original destination generation."""
        if (
            context.secret_store.get(self.prepared.credential_id)
            != self.prepared.expected_current
        ):
            raise WorkspaceError("The confirmed replacement key changed; check again")
        binding = self.workspace.destination_database_binding
        if binding is None:
            raise WorkspaceError("The recovery destination database authority is unavailable")
        context.odoo_database_bindings.assert_current(
            binding, actor=actor, capability=Capability.EXPORT_PLAN_EXECUTE
        )


def _current_inputs(
    context: WebContext,
    workspace_id: str,
    *,
    actor: Actor,
    expected_revision: int,
    expected_run_id: str,
    expected_snapshot_hash: str,
    expected_preflight_hash: str,
    allow_active: bool = False,
) -> _RecoveryCheckInputs:
    """Resolve current persisted evidence and generation before any remote I/O."""
    context.workspace_access.require(
        actor, Capability.EXPORT_PLAN_EXECUTE, workspace_id=workspace_id
    )
    if (
        not allow_active
        and context.load_jobs is not None
        and context.load_jobs.active(workspace_id) is not None
    ):
        raise WorkspaceError(
            "Wait for the active transfer job before checking recovery"
        )
    workspace = context.queries.get(workspace_id)
    selection = context.queries.get_source_selection(workspace_id)
    source_schema = context.queries.get_odoo_schema_catalog(workspace_id)
    if selection is None or source_schema is None:
        raise WorkspaceError("The interrupted transfer source evidence is unavailable")
    snapshot = context.transfer_execution.current_snapshot(
        workspace, selection, source_schema
    )
    run = context.execution.current_transfer_run(workspace_id)
    report = workspace.transfer_preflight_report
    if (
        workspace.revision != expected_revision
        or snapshot is None
        or run is None
        or report is None
        or run.run_id != expected_run_id
        or snapshot.semantic_hash != expected_snapshot_hash
        or report.content_hash != expected_preflight_hash
    ):
        raise WorkspaceError(
            "The interrupted transfer changed before recovery was checked"
        )
    require_interrupted_transfer(workspace, snapshot, run)
    binding = workspace.destination_database_binding
    if binding is None:
        raise WorkspaceError(
            "The interrupted transfer has no destination database authority"
        )
    context.odoo_database_bindings.assert_current(
        binding, actor=actor, capability=Capability.EXPORT_PLAN_EXECUTE
    )
    return _RecoveryCheckInputs(workspace, source_schema, snapshot, run)


def _prepare(
    context: WebContext,
    inputs: _RecoveryCheckInputs,
    submitted_key: str,
    *,
    actor: Actor,
    remember_key: bool,
    store_checked_key: bool,
) -> tuple[PreparedTargetCredential, dict[str, object]]:
    """Prepare but do not store a credential, and read actual approved protected values."""
    prepared = (
        prepare_transfer_recovery_credential(
            context.secret_store,
            inputs.workspace,
            expected_original_binding_hash=inputs.snapshot.read_credential_binding_hash,
            submitted_key=submitted_key,
            persistent=remember_key,
        )
        if store_checked_key
        else prepare_target_credential(
            context.secret_store,
            inputs.workspace,
            TargetCredentialRole.DESTINATION_TRANSFER,
            submitted_key,
            persistent=remember_key,
        )
    )
    values = protected_transfer_create_values(context, inputs.workspace, actor=actor)
    hashes = {
        intent.protected_value_hash
        for row in inputs.snapshot.rows
        for intent in row.fields
        if intent.protected_value_hash
    }
    if not hashes.issubset(values):
        raise WorkspaceError("The protected reviewed creation values are unavailable")
    return prepared, values


def _require_metadata_only_snapshot(records: RecordSnapshot) -> None:
    """Recovery requests no business rows through the metadata reader."""
    if (
        not records.complete
        or records.requested_fields
        or any(records.records.values())
    ):
        raise WorkspaceError(
            "The recovery metadata-only read returned unexpected record evidence"
        )


def check_transfer_recovery(
    context: WebContext,
    workspace_id: str,
    *,
    actor: Actor,
    expected_revision: int,
    expected_run_id: str,
    expected_snapshot_hash: str,
    expected_preflight_hash: str,
    submitted_key: str,
    remember_key: bool = False,
) -> TransferRecoveryReview:
    """Probe a proposed replacement key without restoring write authority.

    The result contains only non-secret hashes and reviewed recovery counts.
    It is deliberately not usable by the existing resume call. No secret-store
    mutation, approval mutation, or execution transition occurs here.
    """

    return _check_transfer_recovery(
        context,
        workspace_id,
        actor=actor,
        expected_revision=expected_revision,
        expected_run_id=expected_run_id,
        expected_snapshot_hash=expected_snapshot_hash,
        expected_preflight_hash=expected_preflight_hash,
        submitted_key=submitted_key,
        remember_key=remember_key,
        store_checked_key=False,
    )


def authorize_transfer_recovery_key(
    context: WebContext,
    workspace_id: str,
    *,
    actor: Actor,
    expected_revision: int,
    expected_run_id: str,
    expected_snapshot_hash: str,
    expected_preflight_hash: str,
    submitted_key: str,
    remember_key: bool = False,
) -> TransferRecoveryReview:
    """Explicitly check and store a replacement for a missing destination key.

    A usable original key is never replaced, and a stored replacement can
    only be rechecked. Neither action authorizes resuming a write.
    """
    return _check_transfer_recovery(
        context,
        workspace_id,
        actor=actor,
        expected_revision=expected_revision,
        expected_run_id=expected_run_id,
        expected_snapshot_hash=expected_snapshot_hash,
        expected_preflight_hash=expected_preflight_hash,
        submitted_key=submitted_key,
        remember_key=remember_key,
        store_checked_key=True,
    )


def _check_transfer_recovery(
    context: WebContext,
    workspace_id: str,
    *,
    actor: Actor,
    expected_revision: int,
    expected_run_id: str,
    expected_snapshot_hash: str,
    expected_preflight_hash: str,
    submitted_key: str,
    remember_key: bool,
    store_checked_key: bool,
) -> TransferRecoveryReview:
    def prepare():
        inputs = _current_inputs(
            context,
            workspace_id,
            actor=actor,
            expected_revision=expected_revision,
            expected_run_id=expected_run_id,
            expected_snapshot_hash=expected_snapshot_hash,
            expected_preflight_hash=expected_preflight_hash,
        )
        return inputs, *_prepare(
            context,
            inputs,
            submitted_key,
            actor=actor,
            remember_key=remember_key,
            store_checked_key=store_checked_key,
        )

    inputs, prepared, values = run_local_operation_sync(prepare)
    credential = prepared.credential
    observation = _observe_recovery(context, inputs, credential, values, actor=actor)

    def finish() -> TransferRecoveryReview:
        current = _current_inputs(
            context,
            workspace_id,
            actor=actor,
            expected_revision=expected_revision,
            expected_run_id=expected_run_id,
            expected_snapshot_hash=expected_snapshot_hash,
            expected_preflight_hash=expected_preflight_hash,
        )
        if (
            current != inputs
            or context.secret_store.get(prepared.credential_id)
            != prepared.expected_current
        ):
            raise WorkspaceError(
                "The interrupted transfer or credential changed while checking recovery"
            )
        receipt = _receipt(current, credential, observation, values, actor=actor)
        if store_checked_key:
            newly_stored = prepared.expected_current is None
            if newly_stored:
                commit_target_credential(context.secret_store, prepared)
            try:
                audit_transfer_recovery_credential(
                    context.workspace_states,
                    current.workspace,
                    credential,
                    actor=actor,
                    execution_run_id=current.run.run_id,
                    receipt_hash=receipt.content_hash,
                    original_binding_hash=receipt.original_credential_binding_hash,
                )
            except Exception:
                if newly_stored:
                    rollback_new_transfer_recovery_credential(
                        context.secret_store, prepared
                    )
                raise
        return receipt

    return run_local_operation_sync(finish)


def _observe_recovery(
    context: WebContext,
    inputs: _RecoveryCheckInputs,
    credential: TargetCredential,
    values: dict[str, object],
    *,
    actor: Actor,
) -> _RecoveryObservation:
    """Read exact live metadata and the interrupted outcomes without local owners."""
    snapshot = inputs.snapshot
    destination = replace(
        transfer_destination_workspace(inputs.workspace),
        intended_models=snapshot.readable_models,
    )
    scope = execution_api_scope(snapshot)
    read_identity = context.read_identity_probe(
        destination, credential.secret, snapshot.readable_models
    )
    write_identity = context.write_identity_probe(destination, credential.secret, scope)
    require_recovery_identity(snapshot, inputs.run, read_identity, write_identity)
    metadata, records = context.destination_match_reader(
        destination,
        credential.secret,
        tuple(
            MetadataRequest(
                item.model,
                tuple(
                    sorted(
                        set(item.read_fields)
                        | set(item.lookup_fields)
                        | set(item.write_fields)
                    )
                ),
                all_fields=True,
                include_unique_constraints=True,
            )
            for item in scope.models
        ),
        (),
    )
    _require_metadata_only_snapshot(records)
    if metadata.fingerprint != records.fingerprint:
        raise WorkspaceError("The recovery metadata and target evidence disagree")
    require_transfer_recovery_metadata(snapshot, inputs.source_schema, metadata)
    reader = context.readback_reader_factory(destination, credential.secret, scope)
    recovery = context.reconciliation.assess_recovery(
        inputs.workspace.workspace_id,
        expected_execution_run_id=inputs.run.run_id,
        reader=reader,
        actor=actor,
        write_identity=write_identity,
        write_credential_binding_hash=credential.binding_hash,
        protected_values=values,
    )

    return _RecoveryObservation(read_identity, write_identity, metadata, recovery)


def _receipt(
    inputs: _RecoveryCheckInputs,
    credential: TargetCredential,
    observation: _RecoveryObservation,
    values: dict[str, object],
    *,
    actor: Actor,
) -> TransferRecoveryReview:
    return build_transfer_recovery_review(
        inputs.workspace, inputs.source_schema, inputs.snapshot, inputs.run,
        actor=actor,
        proposed_credential_binding_hash=credential.binding_hash,
        read_identity=observation.read_identity,
        write_identity=observation.write_identity,
        metadata=observation.metadata,
        recovery=observation.recovery,
        protected_values=values,
    )


def confirm_transfer_recovery(
    context: WebContext,
    workspace_id: str,
    *,
    actor: Actor,
    expected_revision: int,
    expected_run_id: str,
    expected_snapshot_hash: str,
    expected_preflight_hash: str,
    check: TransferRecoveryKeyCheck,
) -> ConfirmedTransferRecovery:
    """Repeat the checked live proof inside the explicitly confirmed worker."""
    def current_inputs():
        return _current_inputs(
            context, workspace_id, actor=actor,
            expected_revision=expected_revision, expected_run_id=expected_run_id,
            expected_snapshot_hash=expected_snapshot_hash,
            expected_preflight_hash=expected_preflight_hash,
            allow_active=True,
        )

    def prepare():
        inputs = current_inputs()
        prepared, values = _prepare(
            context, inputs, "", actor=actor, remember_key=False, store_checked_key=True,
        )
        if (
            prepared.expected_current is None
            or check.workspace_id != workspace_id
            or check.execution_run_id != inputs.run.run_id
            or check.authority_hash != transfer_recovery_authority_hash(
                inputs.workspace, inputs.snapshot, inputs.run, actor=actor,
                proposed_credential_binding_hash=prepared.credential.binding_hash,
            )
        ):
            raise WorkspaceError("The confirmed replacement recovery check is no longer current")
        return inputs, prepared, values

    inputs, prepared, values = run_local_operation_sync(prepare)
    observation = _observe_recovery(context, inputs, prepared.credential, values, actor=actor)

    def finish():
        current = current_inputs()
        if (
            current != inputs
            or context.secret_store.get(prepared.credential_id) != prepared.expected_current
        ):
            raise WorkspaceError("The replacement recovery changed while confirming")
        confirmation = check.confirm(
            _receipt(current, prepared.credential, observation, values, actor=actor)
        )
        return ConfirmedTransferRecovery(
            workspace=current.workspace, snapshot=current.snapshot, run=current.run,
            prepared=prepared, values=values,
            read_identity=observation.read_identity, write_identity=observation.write_identity,
            recovery=observation.recovery, confirmation=confirmation,
        )

    return run_local_operation_sync(finish)
