"""Run a read-only transfer recovery check with a proposed replacement key.

The operation never commits a credential, changes a workspace approval or
journal, or constructs a writer. A separate explicit confirmation must use
fresh evidence before any resumed write.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from impodo.application.workspace.execution.transfer_recovery_review import (
    build_transfer_recovery_review,
    require_interrupted_transfer,
    require_recovery_identity,
    require_transfer_recovery_metadata,
)
from impodo.domain.execution.models import ExecutionRun
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution.transfer_recovery import TransferRecoveryReview
from impodo.domain.execution_snapshot import ExecutionSnapshot
from impodo.domain.odoo.contracts import MetadataRequest, RecordSnapshot
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.contracts import OdooSchemaCatalog
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import (
    WorkspaceState,
    transfer_destination_workspace,
)
from impodo.web.context import WebContext
from impodo.web.target_credentials import (
    PreparedTargetCredential,
    TargetCredentialRole,
    prepare_target_credential,
)

from .page_reads import run_local_operation_sync
from .transfer_protected_values import protected_transfer_create_values


@dataclass(frozen=True, slots=True, repr=False)
class _RecoveryCheckInputs:
    workspace: WorkspaceState
    source_schema: OdooSchemaCatalog
    snapshot: ExecutionSnapshot
    run: ExecutionRun


def _current_inputs(
    context: WebContext,
    workspace_id: str,
    *,
    actor: Actor,
    expected_revision: int,
    expected_run_id: str,
    expected_snapshot_hash: str,
    expected_preflight_hash: str,
) -> _RecoveryCheckInputs:
    """Resolve current persisted evidence and generation before any remote I/O."""
    context.workspace_access.require(
        actor, Capability.EXPORT_PLAN_EXECUTE, workspace_id=workspace_id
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
) -> tuple[PreparedTargetCredential, dict[str, object]]:
    """Prepare but do not store a credential, and read actual approved protected values."""
    values = protected_transfer_create_values(context, inputs.workspace, actor=actor)
    hashes = {
        intent.protected_value_hash
        for row in inputs.snapshot.rows
        for intent in row.fields
        if intent.protected_value_hash
    }
    if not hashes.issubset(values):
        raise WorkspaceError("The protected reviewed creation values are unavailable")
    prepared = prepare_target_credential(
        context.secret_store,
        inputs.workspace,
        TargetCredentialRole.DESTINATION_TRANSFER,
        submitted_key,
        persistent=remember_key,
    )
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
        )

    inputs, prepared, values = run_local_operation_sync(prepare)
    credential = prepared.credential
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
        workspace_id,
        expected_execution_run_id=inputs.run.run_id,
        reader=reader,
        actor=actor,
        write_identity=write_identity,
        write_credential_binding_hash=credential.binding_hash,
        protected_values=values,
    )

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
        return build_transfer_recovery_review(
            current.workspace,
            current.source_schema,
            current.snapshot,
            current.run,
            actor=actor,
            proposed_credential_binding_hash=credential.binding_hash,
            read_identity=read_identity,
            write_identity=write_identity,
            metadata=metadata,
            recovery=recovery,
            protected_values=values,
        )

    return run_local_operation_sync(finish)
