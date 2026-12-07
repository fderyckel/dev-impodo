"""Read the exact protected defaults shared by transfer write and recovery."""

from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import WorkspaceState
from impodo.web.context import WebContext


def protected_transfer_create_values(
    context: WebContext,
    workspace: WorkspaceState,
    *,
    actor: Actor,
) -> dict[str, object]:
    """Open exact create-only values only at the write/read-back boundary."""

    plan = workspace.destination_match_plan
    if plan is None or plan.create_field_evidence_id is None:
        return {}
    access = context.workspace_access.resolve(
        workspace.workspace_id,
        actor=actor,
        capability=Capability.PROTECTED_EVIDENCE_READ,
    )
    evidence = context.destination_create_fields.read(access.project_id, plan)
    if evidence is None:
        return {}
    values: dict[str, object] = {}
    for item in evidence.values:
        if item.provider_kind not in {
            "odoo_default",
            "fixed_value",
            "existing_reference",
        }:
            continue
        if item.value is None:
            raise WorkspaceError(
                f"Protected create-only value is missing for {item.model}.{item.field_name}",
                load_failure_code="LOAD_PROTECTED_CREATE_ONLY_VALUE_IS_MISSING_FOR_CONTEXT_CONTEXT",
            )
        previous = values.get(item.value_hash, item.value)
        if previous != item.value:
            raise WorkspaceError(
                "Protected create-only values are inconsistent",
                load_failure_code="LOAD_PROTECTED_CREATE_ONLY_VALUES_ARE_INCONSISTENT",
            )
        values[item.value_hash] = item.value
    return values
