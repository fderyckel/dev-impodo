"""Qualify one retained fictional Product through independent offline restoration.

Only the disposable local supervisor controls source availability. The helper
uses the real saved-data, archive and shared restore services, and refuses any
write outside the already-qualified Product namespace.
"""

from __future__ import annotations

import json
import socket
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic, sleep
from traceback import extract_tb
from typing import TYPE_CHECKING
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.domain.execution.models import ExecutionRunStatus
from impodo.domain.execution.odoo_scope import OdooApiScope, execution_api_scope
from impodo.domain.execution_snapshot import ExecutionSnapshot, FieldIntent
from impodo.domain.odoo_saved_data import SavedOdooRestoreProfile
from impodo.domain.serialization import canonical_json
from impodo.web.app import create_local_app
from impodo.web.composition.page_reads import run_local_operation_sync
from impodo.web.composition.saved_odoo_data import (
    saved_capture_access,
    saved_source_companies,
)
from impodo.web.composition.saved_odoo_restore import restore_saved_odoo_data
from impodo.web.target_credentials import target_read_credential_id
from scripts.qualify_row_inclusion_transfer import stop_context
from tests.support.browser_scenarios import ProjectWorkspaceBuilder
from tests.support.identity import resolve_local_actor

if TYPE_CHECKING:
    from impodo.domain.workspace.destination_matching import DestinationMatchPlan
    from impodo.web.context import WebContext
    from scripts.qualify_odoo_to_odoo_product import (
        ProductFixture,
        QualificationTargets,
    )


class SavedProductQualificationError(RuntimeError):
    """A value-free failure in the disposable saved-data scenario."""


_PRODUCT_WRITE_FIELDS = frozenset({
    "default_code", "name", "type", "categ_id", "company_id", "uom_id", "uom_ids",
})
# Native Product metadata may require checked defaults for stored editable
# fields that were not captured. These are *read-back expectations only*.
# Neither field can enter the actual synthetic Product write namespace.
_PRODUCT_DEFAULT_EXPECTATIONS = frozenset({"type", "service_tracking", "base_unit_count"})
_PRODUCT_GUARD_CHECKS = frozenset({
    "target_binding", "one_write", "model", "operation", "identity", "unscoped",
    "write_fields", "expectations", "reference_value", "name_value",
    "create_identity_fields", "field_uniqueness", "api_scope",
})


class _SyntheticProductWriteGuardError(SavedProductQualificationError):
    """Retain only closed predicate labels, never preview values or field names."""

    def __init__(self, message: str, failed_checks: tuple[str, ...]):
        super().__init__(message)
        self.failed_checks = tuple(sorted(set(failed_checks) & _PRODUCT_GUARD_CHECKS))


_ARCHIVE_FAILURE_CODES = {
    "The saved archive belongs to another source": "ARCHIVE_OWNER_MISMATCH",
    "The saved archive evidence is incomplete or changed": "ARCHIVE_CAPTURE_EVIDENCE_MISMATCH",
    "The saved archive model evidence is incomplete": "ARCHIVE_MODEL_EVIDENCE_MISMATCH",
    "The saved archive relationship evidence is missing": "ARCHIVE_RELATIONSHIP_EVIDENCE_MISSING",
    "The saved archive relationship evidence is missing or changed": "ARCHIVE_RELATIONSHIP_EVIDENCE_MISMATCH",
    "The saved source filter is unavailable": "ARCHIVE_FILTER_UNAVAILABLE",
    "Protected Odoo provenance has expired": "ARCHIVE_PROVENANCE_EXPIRED",
    "Saved Odoo archive metadata is invalid": "ARCHIVE_METADATA_INVALID",
    "Saved Odoo archive matching fields are invalid": "ARCHIVE_MATCHING_FIELDS_INVALID",
    "Saved Odoo archive required values are invalid": "ARCHIVE_REQUIRED_VALUES_INVALID",
    "Saved Odoo archive relationship coverage is incomplete": "ARCHIVE_RELATIONSHIP_COVERAGE_INCOMPLETE",
    "Saved Odoo archive hierarchy scope is invalid": "ARCHIVE_HIERARCHY_SCOPE_INVALID",
    "Saved restore hierarchy records must use the reviewed existing-only policy": "RESTORE_HIERARCHY_POLICY_INVALID",
    "Saved restore hierarchy records must use the reviewed existing-only policy.": "RESTORE_HIERARCHY_POLICY_INVALID",
}


def saved_failure_diagnostics(error: Exception) -> dict[str, object]:
    """Report code locations and exact allowlisted conditions, never free-form values."""
    repository = Path(__file__).resolve().parents[1]
    frames = []
    for frame in extract_tb(error.__traceback__):
        try:
            relative = Path(frame.filename).resolve().relative_to(repository)
        except ValueError:
            continue
        if relative.parts[0] == "scripts" or relative.parts[:2] == ("src", "impodo"):
            frames.append({"file": relative.as_posix(), "line": frame.lineno, "function": frame.name})
    result: dict[str, object] = {
        "code": _ARCHIVE_FAILURE_CODES.get(str(error), "UNCLASSIFIED_FAILURE"),
        "frames": frames[-12:],
    }
    if isinstance(error, _SyntheticProductWriteGuardError):
        result.update(code="RESTORE_PRODUCT_TARGET_GUARD", failed_checks=list(error.failed_checks))
    return result


def require_disposable_source_control(
    targets: QualificationTargets, control: Path,
) -> None:
    """Refuse source suspension outside the exact fictional local setup."""
    source, destination = targets.source, targets.destination
    if (
        source.connection_mode != "LOCAL"
        or destination.connection_mode != "LOCAL"
        or not source.database.startswith("impodo_src_")
        or not destination.database.startswith("impodo_dst_")
        or any(
            urlsplit(config.base_url).scheme != "http"
            or urlsplit(config.base_url).hostname != "127.0.0.1"
            or urlsplit(config.base_url).port is None
            for config in (source, destination)
        )
        or urlsplit(source.base_url).port == urlsplit(destination.base_url).port
        or not control.is_dir()
        or control.is_symlink()
        or control.name != "source-control"
        or not control.parent.name.startswith("trial.")
        or any(control.iterdir())
    ):
        raise SavedProductQualificationError(
            "Offline restoration requires a fresh supervisor-owned disposable local source"
        )


def _request(control: Path, action: str, timeout: float) -> None:
    """The supervisor acts only on processes it owns; no PID is accepted here."""
    marker = control / f"{action}.request"
    with marker.open("x", encoding="utf-8"):
        pass
    deadline = monotonic() + timeout
    acknowledgement = control / f"{action}.ack"
    while monotonic() < deadline:
        if acknowledgement.is_file():
            return
        sleep(0.2)
    raise SavedProductQualificationError("The disposable source supervisor did not acknowledge its action")


def _source_reachable(source_url: str) -> bool:
    endpoint = urlsplit(source_url)
    try:
        with socket.create_connection((str(endpoint.hostname), int(endpoint.port or 0)), timeout=1):
            return True
    except OSError:
        return False


@contextmanager
def _offline_source(control: Path, source_url: str):
    """Prove actual source unavailability, then restore service for cleanup."""
    try:
        _request(control, "offline", 60)
        if _source_reachable(source_url):
            raise SavedProductQualificationError("The disposable source remained reachable")
        yield
        if _source_reachable(source_url):
            raise SavedProductQualificationError("The disposable source returned during restoration")
    finally:
        _request(control, "online", 180)
        if not _source_reachable(source_url):
            raise SavedProductQualificationError("The disposable source did not restart for cleanup")


def _native_default_expectation(intent: FieldIntent, *, operation: str) -> bool:
    """Admit known native defaults as protected read-back, never as writes."""
    digest = intent.protected_value_hash
    return (
        operation == "CREATE"
        and intent.field in _PRODUCT_DEFAULT_EXPECTATIONS
        and intent.action == "EXPECT_PROTECTED"
        and intent.kind == "scalar"
        and intent.value is None
        and digest.startswith("sha256:")
        and len(digest) == 71
        and all(char in "0123456789abcdef" for char in digest[7:])
        and not any((
            intent.relation_operation, intent.related_model,
            intent.related_identity_fields, intent.related_scope_fields,
            intent.dependency_strength, intent.dependency_row_ids,
            intent.target_binding_hashes, intent.incoming_projection_field,
            intent.defer_on_create,
        ))
    )


def _require_fixture_write(
    snapshot: ExecutionSnapshot | None,
    *,
    target_hash: str,
    fixture: ProductFixture,
    operation: str,
    scope: OdooApiScope | None = None,
) -> None:
    """Check the fresh shared snapshot before allowing its real native writer."""
    if snapshot is None or snapshot.target_hash != target_hash:
        raise _SyntheticProductWriteGuardError(
            "The saved restore did not bind the intended destination", ("target_binding",),
        )
    rows = tuple(row for row in snapshot.rows if row.disposition in {"CREATE", "UPDATE"})
    if snapshot.write_count != 1 or len(rows) != 1:
        raise _SyntheticProductWriteGuardError(
            "The saved restore includes unexpected writes", ("one_write",),
        )
    row = rows[0]
    values = {field.field: field.value for field in row.fields if field.action == "SET_VALUE"}
    expectations = tuple(field for field in row.fields if field.action == "EXPECT_PROTECTED")
    other_fields = tuple(field for field in row.fields if field.action != "EXPECT_PROTECTED")
    try:
        exact_scope = execution_api_scope(snapshot)
        scope_ok = (
            (scope is None or scope.semantic_hash == exact_scope.semantic_hash)
            and all(
                not model.write_fields
                or (model.model == "product.template" and set(model.write_fields) <= _PRODUCT_WRITE_FIELDS)
                for model in exact_scope.models
            )
        )
    except (TypeError, ValueError, KeyError):
        scope_ok = False
    checks = {
        "model": row.target_model == "product.template",
        "operation": row.disposition == operation and operation in {"CREATE", "UPDATE"},
        "identity": row.business_identity == (fixture.reference,),
        "unscoped": not row.business_scope,
        "write_fields": all(
            field.field in _PRODUCT_WRITE_FIELDS
            and field.action in {"SET_VALUE", "SET_NULL", "SET_PROTECTED", "OMIT"}
            for field in other_fields
        ),
        "expectations": all(_native_default_expectation(field, operation=operation) for field in expectations),
        "reference_value": all(
            field.field != "default_code"
            or (field.action == "SET_VALUE" and field.value == fixture.reference)
            for field in row.fields
        ),
        "name_value": all(
            field.field != "name"
            or (field.action == "SET_VALUE" and field.value == fixture.name)
            for field in row.fields
        ),
        "create_identity_fields": operation != "CREATE" or {"default_code", "name"} <= values.keys(),
        "field_uniqueness": len({field.field for field in row.fields}) == len(row.fields),
        "api_scope": scope_ok,
    }
    failed_checks = tuple(name for name, passed in checks.items() if not passed)
    if failed_checks:
        raise _SyntheticProductWriteGuardError(
            "The saved restore exceeds the synthetic Product namespace", failed_checks,
        )


def _portable_product_settings(matched: DestinationMatchPlan) -> dict[str, object]:
    """Use the same closed profile shape as the actual saved-data form."""
    return {
        "keys": {item.model: list(item.key_fields) for item in matched.model_matches},
        "scopes": {
            item.model: list(item.scope_fields)
            for item in matched.model_matches if item.scope_fields
        },
        "rules": {},
        "defaults": {"product.template": {"type": {"provider": "odoo_default", "value": None}}},
    }


def qualify_saved_product(
    context: WebContext,
    *,
    workspace_id: str,
    targets: QualificationTargets,
    fixture: ProductFixture,
    expected_rows: Mapping[str, int],
    root: Path,
    control: Path,
    remove_previous_product: Callable[[], None],
    verify_destination: Callable[[], int],
    evidence: dict[str, object],
) -> int:
    """Retain/export, stop the source, independently import, restore and repeat."""

    evidence["saved_stage"] = "configure_capture"
    require_disposable_source_control(targets, control)
    saved = context.saved_odoo_data
    archive = context.saved_odoo_archive
    if saved is None or archive is None:
        raise SavedProductQualificationError("Saved data is unavailable in the qualification app")
    identity = context.identity_resolver.resolve({"authenticated": True})
    actor = identity.actor
    companies = saved_source_companies(context, workspace_id, actor=actor)
    selected = tuple(company for company in companies if company.company_id == targets.source_company_id)
    if len(selected) != 1:
        raise SavedProductQualificationError("The saved source company changed")

    def access(fresh, base):
        return saved_capture_access(
            context, fresh, base, actor=actor, scope=identity.organization_scope,
            authorization_receipt=identity.authorization,
        )

    definition = saved.configure(
        workspace_id, actor=actor, label="Fictional Product saved qualification",
        source_company=selected[0], all_fields=False,
        operation_id=str(uuid4()), access_factory=access,
    )
    version = saved.refresh(
        definition.project_id, definition.saved_data_id, actor=actor,
        expected_revision=definition.revision, operation_id=str(uuid4()),
        access_factory=access,
    )
    if dict(version.row_counts) != dict(expected_rows):
        raise SavedProductQualificationError("The retained Product model population changed")
    evidence["saved_capture_complete"] = True
    evidence["saved_stage"] = "destination_profile"
    source_state = context.queries.get(version.workspace_id)
    source_key_id = target_read_credential_id(source_state)

    destination = targets.destination
    destination_reader = Json2ReadConnector(destination)
    destination_company = tuple(
        company for company in destination_reader.get_company_access().choices
        if company.company_id == targets.destination_company_id
    )
    if len(destination_company) != 1:
        raise SavedProductQualificationError("The saved destination company changed")
    current = context.queries.get(workspace_id)
    matched = current.destination_match_plan
    if matched is None or not matched.ready:
        raise SavedProductQualificationError("The exact ordinary Product match is unavailable")
    settings = _portable_product_settings(matched)
    now = datetime.now(UTC)
    profile = SavedOdooRestoreProfile(
        str(uuid4()), definition.project_id, definition.saved_data_id,
        "Fictional restore destination", 1, destination.connection_mode,
        destination.base_url, destination.database, destination_company[0].name,
        None, canonical_json(settings), now, now,
    )
    run_local_operation_sync(
        saved.repository.save_restore_profile, profile, expected_revision=None,
    )
    evidence["saved_stage"] = "archive_export"
    password = token_urlsafe(32)
    package = archive.export_version(
        definition.project_id, definition.saved_data_id, version.version_number,
        destination=root / "retained.impodo", password=password, actor=actor,
    )
    evidence["saved_package_exported"] = True
    evidence["saved_stage"] = "independent_installation"
    remove_previous_product()
    independent = create_local_app(
        str(root / "independent"), secret_store=MemorySecretStore(),
    )
    independent_context = independent.state.context
    try:
        with _offline_source(control, targets.source.base_url):
            evidence["saved_source_physically_offline"] = True
            evidence["saved_stage"] = "archive_import"
            independent_saved = independent_context.saved_odoo_data
            independent_archive = independent_context.saved_odoo_archive
            if independent_archive is None or independent_saved is None:
                raise SavedProductQualificationError("The receiving installation lacks saved-data support")
            independent_actor = resolve_local_actor(independent_context)
            workspace = ProjectWorkspaceBuilder(independent_context).create(
                name="Independent fictional saved Product", source_system="Odoo",
                source_mode="ODOO",
            )
            project = independent_context.migration_workspaces.get(
                workspace.workspace_id, actor=independent_actor,
            ).project_id
            imported = independent_archive.import_version(
                project, package, password=password, actor=independent_actor,
            )
            imported_version = independent_saved.repository.get_version(
                project, imported.saved_data_id, 1,
            )
            if (
                imported_version.data_version_id == version.data_version_id
                or dict(imported_version.row_counts) != dict(expected_rows)
                or independent_context.secret_store.get(source_key_id) is not None
            ):
                raise SavedProductQualificationError("The independent import did not preserve isolated source ownership")
            profiles = independent_saved.repository.list_restore_profiles(
                project, imported.saved_data_id,
            )
            if (
                len(profiles) != 1
                or profiles[0].credential_workspace_id is not None
                or json.loads(profiles[0].settings_json) != settings
            ):
                raise SavedProductQualificationError("The portable restore choices changed or retained credentials")
            evidence["saved_independent_import"] = True
            independent_identity = independent_context.identity_resolver.resolve({"authenticated": True})
            target_hash = destination_reader.get_target_fingerprint().target_hash
            original_writer = independent_context.write_executor_factory
            expected_operation = "CREATE"
            writes: list[str] = []

            def guarded_writer(state, key, scope):
                current_state = independent_context.queries.get(state.workspace_id)
                selection = independent_context.queries.get_source_selection(state.workspace_id)
                schema = independent_context.queries.get_odoo_schema_catalog(state.workspace_id)
                if selection is None or schema is None:
                    raise SavedProductQualificationError("The retained restore preview is unavailable")
                snapshot = independent_context.transfer_execution.current_snapshot(
                    current_state, selection, schema,
                )
                _require_fixture_write(
                    snapshot, target_hash=target_hash, fixture=fixture, operation=expected_operation,
                    scope=scope,
                )
                writes.append(expected_operation)
                return original_writer(state, key, scope)

            def restore(saved_profile, *, check_only: bool):
                return restore_saved_odoo_data(
                    independent_context, project, imported.saved_data_id, 1,
                    actor=independent_identity.actor,
                    scope=independent_identity.organization_scope,
                    authorization_receipt=independent_identity.authorization,
                    operation_id=str(uuid4()), profile=saved_profile,
                    api_key=destination.api_key, progress=lambda *_args: None,
                    check_only=check_only,
                )

            def checked_profile(profile_id):
                return independent_saved.repository.get_restore_profile(
                    project, imported.saved_data_id, profile_id,
                )

            with patch.object(independent_context, "write_executor_factory", guarded_writer):
                evidence["saved_stage"] = "destination_check"
                checked = restore(profiles[0], check_only=True)
                if checked.issues or checked.verified or writes:
                    raise SavedProductQualificationError("The offline destination check did not finish read-only")
                evidence["saved_stage"] = "first_restore"
                first = restore(checked_profile(checked.profile_id), check_only=False)
                if first.issues or not first.verified or writes != ["CREATE"]:
                    raise SavedProductQualificationError("The first offline saved restore did not verify exactly one creation")
                run = independent_context.execution.current_transfer_run(first.workspace_id)
                reconciliation = independent_context.reconciliation.current(first.workspace_id)
                if (
                    run is None or run.status is not ExecutionRunStatus.COMPLETED
                    or run.committed_count != 1 or reconciliation is None
                    or reconciliation.verified_write_count != 1
                    or reconciliation.fallout_count or reconciliation.unknown_count
                ):
                    raise SavedProductQualificationError("The saved restore journal or read-back is incomplete")
                restored_id = verify_destination()
                evidence["saved_first_restore_verified"] = True
                expected_operation = "UPDATE"
                evidence["saved_stage"] = "repeat_restore"
                repeat = restore(checked_profile(first.profile_id), check_only=False)
                if (
                    repeat.issues or not repeat.verified
                    or writes not in (["CREATE"], ["CREATE", "UPDATE"])
                    or verify_destination() != restored_id
                ):
                    raise SavedProductQualificationError("The repeated offline restore changed the Product identity")
                evidence["saved_repeat_zero_duplicate_creations"] = True
                evidence["saved_repeat_product_updates"] = writes.count("UPDATE")
        evidence["saved_stage"] = "source_restarted"
        evidence["saved_source_restarted_for_cleanup"] = True
        return restored_id
    finally:
        stop_context(independent_context)
