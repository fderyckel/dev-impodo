"""Validate a fresh credential's recovery evidence without reopening write authority."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from datetime import UTC, datetime

from impodo.domain.execution.models import (
    ExecutionRowAttempt,
    ExecutionRowStatus,
    ExecutionRun,
    ExecutionRunStatus,
)
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution.recovery import classify_recovery
from impodo.domain.execution.transfer_recovery import (
    TransferRecoveryConfirmation,
    TransferRecoveryReview,
)
from impodo.domain.execution_snapshot import ExecutionSnapshot
from impodo.domain.mapping.create_field_policy import (
    CreateFieldCoverage,
    evaluate_create_field,
    required_create_hook_inputs,
)
from impodo.domain.odoo.compatibility import OdooOperation, assess_odoo_operation
from impodo.domain.odoo.contracts import MetadataSnapshot, metadata_snapshot_payload
from impodo.domain.odoo.field_capabilities import is_editable_scalar_field
from impodo.domain.odoo.transfer_field_capabilities import (
    is_transferable_relationship_field,
)
from impodo.domain.reconciliation import ReconciliationRun
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Actor
from impodo.domain.shared.models import OdooReadIdentity, OdooWriteIdentity
from impodo.domain.workspace.contracts import OdooSchemaCatalog, SchemaField
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import SourceMode, WorkspaceState


def require_interrupted_transfer(
    workspace: WorkspaceState,
    snapshot: ExecutionSnapshot,
    run: ExecutionRun,
) -> None:
    """Keep the original approved transfer and current database binding intact."""
    report = workspace.transfer_preflight_report
    approval = workspace.transfer_review_approval
    binding = workspace.destination_database_binding
    if (
        workspace.source_mode is not SourceMode.ODOO
        or not workspace.destination_verified
        or report is None
        or approval is None
        or binding is None
        or binding.generation_hash != workspace.destination_database_generation_hash
        or not workspace.transfer_preflight_ready(
            source_selection_hash=report.source_selection_hash,
            source_schema_hash=report.source_schema_hash,
        )
        or snapshot.workspace_id != workspace.workspace_id
        or snapshot.preflight_result_hash != report.content_hash
        or run.workspace_id != workspace.workspace_id
        or run.status is not ExecutionRunStatus.RUNNING
        or run.snapshot_hash != snapshot.semantic_hash
        or run.snapshot_root_hash != snapshot.root_hash
        or run.preflight_run_id != snapshot.preflight_run_id
        or run.target_hash != snapshot.target_hash
        or run.target_database != snapshot.target_database
        or snapshot.read_credential_binding_hash != run.write_credential_binding_hash
        or snapshot.read_credential_binding_hash
        != workspace.destination_verified_credential_binding_hash
        or not assess_odoo_operation(
            snapshot.target_odoo_version, OdooOperation.RECOVER
        ).allowed
    ):
        raise WorkspaceError(
            "Review the current interrupted transfer and database before checking recovery"
        )


def require_recovery_identity(
    snapshot: ExecutionSnapshot,
    run: ExecutionRun,
    read_identity: OdooReadIdentity,
    write_identity: OdooWriteIdentity,
) -> None:
    """New authentication must prove precisely the original read/write identity."""
    scope = execution_api_scope(snapshot)
    if (
        read_identity.target_hash != snapshot.target_hash
        or write_identity.target_hash != snapshot.target_hash
        or read_identity.principal_hash != snapshot.read_principal_hash
        or read_identity.permission_hash != snapshot.read_permission_hash
        or read_identity.context_hash != snapshot.read_context_hash
        or read_identity.readable_models != snapshot.readable_models
        or write_identity.principal_hash != run.write_principal_hash
        or write_identity.permission_hash != run.write_permission_hash
        or write_identity.context_hash != run.write_context_hash
        or write_identity.principal_hash != read_identity.principal_hash
        or write_identity.context_hash != read_identity.context_hash
        or write_identity.readable_models != tuple(item.model for item in scope.models)
        or write_identity.writable_models
        != tuple(item.model for item in scope.models if item.write_fields)
    ):
        raise WorkspaceError(
            "The recovery key changed the reviewed Odoo target, principal, permissions or company context"
        )


def _expected_fields(
    snapshot: ExecutionSnapshot,
    source_schema: OdooSchemaCatalog,
) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], str]]:
    """Index exact reviewed field types and relationship models once."""
    types = {
        (model.name, field.name): field.type
        for model in source_schema.models
        for field in model.fields
    }
    relations = {
        (model.name, field.name): field.relation
        for model in source_schema.models
        for field in model.fields
        if field.relation is not None
    }
    for dataset in snapshot.datasets:
        for field, kind in dataset.field_types:
            key = (dataset.target_model, field)
            if key in types and types[key] != kind:
                raise WorkspaceError(
                    "Recovery cannot qualify a changed reviewed field type"
                )
            types[key] = kind
    for row in snapshot.rows:
        for intent in row.fields:
            if intent.kind != "relation" or intent.action == "OMIT":
                continue
            key = (row.target_model, intent.field)
            if not intent.related_model or (
                key in relations and relations[key] != intent.related_model
            ):
                raise WorkspaceError(
                    "Recovery cannot qualify a changed reviewed relationship"
                )
            relations[key] = intent.related_model
    return types, relations


def require_transfer_recovery_metadata(
    snapshot: ExecutionSnapshot,
    source_schema: OdooSchemaCatalog,
    metadata: MetadataSnapshot,
) -> None:
    """Require current metadata for every frozen read/write/lookup field."""
    scope = execution_api_scope(snapshot)
    models = set(metadata.models)
    fingerprint = metadata.fingerprint
    if (
        not metadata.complete
        or fingerprint.target_hash != snapshot.target_hash
        or fingerprint.database != snapshot.target_database
        or fingerprint.odoo_version != snapshot.target_odoo_version
        or dict(fingerprint.module_versions) != dict(snapshot.target_module_versions)
        or models != {item.model for item in scope.models}
        or any(name != item.model for name, item in metadata.models.items())
        or "Odoo unique-constraint access unavailable" in metadata.limitations
    ):
        raise WorkspaceError(
            "The recovery destination schema or module evidence changed"
        )
    types, relations = _expected_fields(snapshot, source_schema)
    source_fields = {
        (model.name, field.name): field
        for model in source_schema.models
        for field in model.fields
    }
    digits = {
        (dataset.target_model, name): value
        for dataset in snapshot.datasets
        for name, value in dataset.field_digits
    }
    for item in scope.models:
        fields = metadata.models[item.model].fields
        for name in (
            set(item.read_fields) | set(item.lookup_fields) | set(item.write_fields)
        ):
            key = (item.model, name)
            field = fields.get(name)
            if (
                field is None
                or key not in types
                or field.type != types[key]
                or field.relation != relations.get(key)
                or name in item.lookup_fields
                and field.searchable is not True
                or key in digits
                and field.digits != digits[key]
            ):
                raise WorkspaceError(
                    f"Recovery cannot qualify the reviewed field {item.model}.{name}"
                )
            source = source_fields.get(key)
            if (
                source is not None
                and source.type == "selection"
                and not {code for code, _ in source.selection}.issubset(
                    code for code, _ in field.selection
                )
            ):
                raise WorkspaceError(
                    f"The recovery selection options changed for {item.model}.{name}"
                )
            if name in item.write_fields and not (
                not field.readonly
                and is_transferable_relationship_field(
                    SchemaField(**asdict(field)), models
                )
                if field.relation is not None
                else is_editable_scalar_field(field)
            ):
                raise WorkspaceError(
                    f"The recovery write capability changed for {item.model}.{name}"
                )


def _require_pending_create_fields(
    snapshot: ExecutionSnapshot,
    classified: tuple[ExecutionRowAttempt, ...],
    metadata: MetadataSnapshot,
    protected_values: Mapping[str, object],
) -> None:
    """Check required fields/defaults only for creates not already committed."""
    pending = {
        item.row_id
        for item in classified
        if item.status in {ExecutionRowStatus.PLANNED, ExecutionRowStatus.RETRY_READY}
    }
    # Equal field shapes share a single metadata check, independent of count.
    shapes: dict[str, set[frozenset[str]]] = {}
    for row in snapshot.rows:
        if row.row_id not in pending or row.disposition != "CREATE":
            continue
        defaults = metadata.create_defaults.get(row.target_model, {})
        for intent in row.fields:
            if intent.action == "EXPECT_PROTECTED" and (
                intent.field not in defaults
                or intent.protected_value_hash not in protected_values
                or content_hash(defaults[intent.field])
                != content_hash(protected_values[intent.protected_value_hash])
            ):
                raise WorkspaceError(
                    f"The reviewed creation default changed for {row.target_model}.{intent.field}"
                )
        provided = frozenset(
            intent.field
            for intent in row.fields
            if intent.action not in {"OMIT", "SET_NULL"} and not intent.defer_on_create
        )
        shapes.setdefault(row.target_model, set()).add(provided)
    for model, field_shapes in shapes.items():
        fields = metadata.models[model].fields
        for provided in field_shapes:
            if required_create_hook_inputs(model, provided) - provided:
                raise WorkspaceError(
                    f"The reviewed required creation inputs changed for {model}"
                )
            for field in fields.values():
                if not field.required:
                    continue
                assessment = evaluate_create_field(
                    SchemaField(**asdict(field)),
                    provided=field.name in provided,
                    handling=None,
                    target_model=model,
                    odoo_version=snapshot.target_odoo_version,
                )
                if assessment.coverage not in {
                    CreateFieldCoverage.PROVIDED,
                    CreateFieldCoverage.READONLY_IGNORED,
                    CreateFieldCoverage.ODOO_MANAGED_CONFIRMED,
                }:
                    raise WorkspaceError(
                        f"Recovery needs a new review of required creation field {model}.{field.name}"
                    )


def transfer_recovery_authority_hash(
    workspace: WorkspaceState,
    snapshot: ExecutionSnapshot,
    run: ExecutionRun,
    *,
    actor: Actor,
    proposed_credential_binding_hash: str,
) -> str:
    """Identify the current local authority for a session recovery check."""
    require_interrupted_transfer(workspace, snapshot, run)
    report = workspace.transfer_preflight_report
    approval = workspace.transfer_review_approval
    binding = workspace.destination_database_binding
    if report is None or approval is None or binding is None:
        raise WorkspaceError("The recovery review has no approved database authority")
    return content_hash(
        (
            workspace.workspace_id,
            workspace.revision,
            run.run_id,
            snapshot.semantic_hash,
            snapshot.root_hash,
            report.content_hash,
            approval.content_hash,
            content_hash(asdict(run)),
            binding.content_hash,
            binding.generation_hash,
            snapshot.read_credential_binding_hash,
            proposed_credential_binding_hash,
            content_hash((actor.identity.issuer, actor.identity.subject_id)),
        )
    )


def _metadata_hashes(metadata: MetadataSnapshot) -> tuple[str, str]:
    """Hash complete metadata once, with and without observation time."""
    payload = metadata_snapshot_payload(metadata)
    observed_hash = content_hash(payload)
    fingerprint = metadata.fingerprint.portable_dict()
    fingerprint.pop("snapshot_timestamp")
    payload["fingerprint"] = fingerprint
    return observed_hash, content_hash(payload)


def _readback_contract_hash(recovery: ReconciliationRun) -> str:
    """Retain exact observed outcome evidence independent of check identity/time."""
    payload = recovery.portable_dict(include_hash=False)
    for name in ("reconciliation_id", "verified_at", "verified_by"):
        payload.pop(name)
    payload["rows"] = [
        row.portable_dict()
        for row in sorted(recovery.rows, key=lambda item: item.row_id)
    ]
    return content_hash(payload)


def require_confirmed_replacement_recovery(
    confirmation: TransferRecoveryConfirmation,
    workspace: WorkspaceState,
    snapshot: ExecutionSnapshot,
    run: ExecutionRun,
    recovery: ReconciliationRun,
    *,
    actor: Actor,
    credential_binding_hash: str,
    read_identity: OdooReadIdentity,
    write_identity: OdooWriteIdentity,
) -> None:
    """Admit only the explicitly confirmed fresh proof for this exact old journal."""
    review = confirmation.review
    require_recovery_identity(snapshot, run, read_identity, write_identity)
    if (
        review.authority_hash != transfer_recovery_authority_hash(
            workspace, snapshot, run, actor=actor,
            proposed_credential_binding_hash=credential_binding_hash,
        )
        or review.proposed_credential_binding_hash != credential_binding_hash
        or review.target_hash != snapshot.target_hash
        or review.api_scope_hash != execution_api_scope(snapshot).semantic_hash
        or review.read_principal_hash != read_identity.principal_hash
        or review.read_permission_hash != read_identity.permission_hash
        or review.write_permission_hash != write_identity.permission_hash
        or review.context_hash != read_identity.context_hash
        or review.recovery_hash != recovery.semantic_hash
        or review.readback_contract_hash != _readback_contract_hash(recovery)
        or recovery.verification_credential_binding_hash != credential_binding_hash
    ):
        raise WorkspaceError("The confirmed replacement recovery authority changed; check again")


def build_transfer_recovery_review(
    workspace: WorkspaceState,
    source_schema: OdooSchemaCatalog,
    snapshot: ExecutionSnapshot,
    run: ExecutionRun,
    *,
    actor: Actor,
    proposed_credential_binding_hash: str,
    read_identity: OdooReadIdentity,
    write_identity: OdooWriteIdentity,
    metadata: MetadataSnapshot,
    recovery: ReconciliationRun,
    protected_values: Mapping[str, object],
) -> TransferRecoveryReview:
    """Bind actual, complete, read-only evidence; never change the journal."""
    require_interrupted_transfer(workspace, snapshot, run)
    require_recovery_identity(snapshot, run, read_identity, write_identity)
    require_transfer_recovery_metadata(snapshot, source_schema, metadata)
    if (
        workspace.destination_odoo_connection_mode is None
        or metadata.fingerprint.connection_mode
        != workspace.destination_odoo_connection_mode.value
    ):
        raise WorkspaceError(
            "Recovery cannot qualify a changed destination connection mode"
        )
    if (
        recovery.verification_credential_binding_hash
        != proposed_credential_binding_hash
    ):
        raise WorkspaceError("Recovery read-back used a different checking credential")
    classified = classify_recovery(snapshot, run, recovery)
    _require_pending_create_fields(snapshot, classified, metadata, protected_values)
    binding = workspace.destination_database_binding
    report = workspace.transfer_preflight_report
    approval = workspace.transfer_review_approval
    if binding is None or report is None or approval is None:
        raise WorkspaceError("The recovery review has no approved database authority")
    observed_metadata_hash, metadata_contract_hash = _metadata_hashes(metadata)
    return TransferRecoveryReview(
        workspace_id=workspace.workspace_id,
        workspace_revision=workspace.revision,
        execution_run_id=run.run_id,
        snapshot_hash=snapshot.semantic_hash,
        snapshot_root_hash=snapshot.root_hash,
        preflight_hash=report.content_hash,
        approval_hash=approval.content_hash,
        journal_hash=content_hash(asdict(run)),
        database_binding_hash=binding.content_hash,
        database_generation_hash=binding.generation_hash,
        original_credential_binding_hash=snapshot.read_credential_binding_hash,
        proposed_credential_binding_hash=proposed_credential_binding_hash,
        target_hash=snapshot.target_hash,
        read_principal_hash=read_identity.principal_hash,
        read_permission_hash=read_identity.permission_hash,
        write_permission_hash=write_identity.permission_hash,
        context_hash=read_identity.context_hash,
        api_scope_hash=execution_api_scope(snapshot).semantic_hash,
        actor_hash=content_hash((actor.identity.issuer, actor.identity.subject_id)),
        observed_metadata_hash=observed_metadata_hash,
        metadata_contract_hash=metadata_contract_hash,
        recovery_hash=recovery.semantic_hash,
        readback_contract_hash=_readback_contract_hash(recovery),
        recovery_decision_hash=content_hash(
            tuple(
                (
                    item.row_id,
                    item.status.value,
                    item.odoo_id,
                    tuple(asdict(receipt) for receipt in item.projected_receipts),
                )
                for item in classified
            )
        ),
        confirmed_count=sum(
            item.status is ExecutionRowStatus.COMMITTED for item in classified
        ),
        waiting_count=sum(
            item.status is not ExecutionRowStatus.COMMITTED for item in classified
        ),
        checked_at=datetime.now(UTC),
    )
