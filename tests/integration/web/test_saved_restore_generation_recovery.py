"""Join retained alias data, a restarted execution journal and database reset.

Odoo is a controlled in-memory server; the Impodo stores, retained artifacts,
registry, generation fences, recovery and execution services are real. This
test never uses a live endpoint.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from itertools import product
from types import SimpleNamespace
from uuid import uuid4

from impodo.application.odoo_saved_data_jobs import SavedOdooActionError
from impodo.domain.execution.models import ExecutionRunStatus
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.odoo.contracts import RecordSnapshot
from impodo.domain.odoo_database_binding import OdooDatabaseGenerationConflict
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Capability
from impodo.domain.shared.models import (
    OdooReadIdentity,
    OdooWriteIdentity,
    TargetRecord,
)
from impodo.domain.workspace.workbench import (
    OdooConnectionMode,
    target_identity_hash,
    transfer_destination_workspace,
)
from impodo.web.app import create_local_app
from impodo.web.composition.saved_odoo_restore import _protected_values
from impodo.web.target_credentials import TargetCredentialRole, get_target_credential
from tests.integration.web import test_aliased_saved_restore_flow as aliases
from tests.integration.web import test_saved_odoo_restore_flow as restores
from tests.support.browser_scenarios import ProjectSetupBrowserTestCase


class _WorkerStopped(BaseException):
    """Simulate loss of the process after native commit, before local receipt."""


class _CommitThenInterrupt(aliases._Writer):
    def __init__(self, server, target_hash, scope):
        super().__init__(
            SimpleNamespace(target_hash=target_hash),
            scope,
            imports_external_ids=server.mode is OdooConnectionMode.REMOTE,
        )
        self.server = server
        self.records = server.records
        self.external_ids = server.external_ids
        self.write_batches = server.write_batches
        self.in_native_load = False

    def _interrupt_after_commit(self):
        if self.server.interrupt:
            self.server.interrupt = False
            raise _WorkerStopped(
                "Fixture committed the native request before the worker stopped"
            )

    def create_rows(self, model, values):
        # A deliberate replacement may reuse an old numeric ID for an
        # unrelated record. The fictional ORM must allocate unused IDs, not
        # overwrite an existing record merely because the fixture is sparse.
        rows = tuple(
            {
                field.removesuffix("/.id"): int(value)
                if field.endswith("/.id")
                else value
                for field, value in row.items()
            }
            for row in values
        )
        highest = max(
            (
                identifier
                for record_model, identifier in self.records
                if record_model == model
            ),
            default=0,
        )
        result = tuple(range(highest + 1, highest + len(rows) + 1))
        self.write_batches.append((model, rows))
        for identifier, row in zip(result, rows, strict=True):
            self.records[(model, identifier)] = row
        if not self.in_native_load:
            self._interrupt_after_commit()
        return result

    def load_create_rows(self, model, values, external_ids):
        self.in_native_load = True
        try:
            result = super().load_create_rows(model, values, external_ids)
        finally:
            self.in_native_load = False
        self._interrupt_after_commit()
        return result


class _OfflineDestination:
    def __init__(self, mode, schema):
        self.mode = mode
        self.schema = schema
        self.records = {
            (aliases.REFERENCE, 901): {"name": aliases.DESTINATION_REFERENCE},
            ("res.partner", 40): {"name": "Target only", aliases.RELATION: False},
        }
        self.external_ids = {}
        self.write_batches = []
        self.calls = []
        self.interrupt = True

    def _admit(self, workspace, key, action):
        if (
            workspace.saved_restore_generation_id is None
            or key != "destination-only-key"
        ):
            raise AssertionError(
                "Only offline retained-data destination access is allowed"
            )
        self.calls.append((action, workspace.workspace_id))
        return target_identity_hash(
            connection_mode=workspace.odoo_connection_mode.value,
            base_url=workspace.odoo_base_url,
            database=workspace.odoo_database,
        )

    def metadata(self, workspace, key):
        self._admit(workspace, key, "metadata")
        return aliases._metadata(workspace, self.schema)

    def read_identity(self, workspace, key, models):
        target = self._admit(workspace, key, "read_identity")
        return OdooReadIdentity(
            target_hash=target,
            principal_hash="sha256:" + "1" * 64,
            permission_hash="sha256:" + "3" * 64,
            context_hash=workspace.odoo_company.context_hash,
            readable_models=tuple(sorted(models)),
            observed_at=datetime.now(UTC).isoformat(),
        )

    def write_identity(self, workspace, key, scope):
        target = self._admit(workspace, key, "write_identity")
        return OdooWriteIdentity(
            target_hash=target,
            principal_hash="sha256:" + "1" * 64,
            permission_hash=content_hash("fictional alias permission"),
            context_hash=workspace.odoo_company.context_hash,
            readable_models=tuple(item.model for item in scope.models),
            writable_models=tuple(
                item.model for item in scope.models if item.write_fields
            ),
            observed_at=datetime.now(UTC).isoformat(),
        )

    def match(self, workspace, key, metadata_requests, record_requests):
        metadata = self.metadata(workspace, key)
        requested = {item.model: item.fields for item in record_requests}
        found = {
            model: tuple(
                TargetRecord(
                    model, identifier, {name: row.get(name) for name in fields}
                )
                for (record_model, identifier), row in self.records.items()
                if record_model == model
                and row["name"]
                in {
                    "Alice",
                    "Bob",
                    aliases.DESTINATION_REFERENCE,
                }
            )
            for model, fields in requested.items()
        }
        return metadata, RecordSnapshot(metadata.fingerprint, found, requested)

    def writer(self, workspace, key, scope):
        target_hash = self._admit(workspace, key, "writer")
        return _CommitThenInterrupt(self, target_hash, scope)

    def readback(self, workspace, key, scope):
        target_hash = self._admit(workspace, key, "readback")
        return _CommitThenInterrupt(self, target_hash, scope)

    def adapters(self):
        return {
            "schema_reader": self.metadata,
            "read_identity_probe": self.read_identity,
            "destination_match_reader": self.match,
            "write_executor_factory": self.writer,
            "write_identity_probe": self.write_identity,
            "readback_reader_factory": self.readback,
        }


def _deny_source(*_args, **_kwargs):
    raise AssertionError("Saved restore must not contact original source Odoo")


class SavedRestoreGenerationRecoveryTests(ProjectSetupBrowserTestCase):
    def _restart(self, server):
        # Reconstruct the complete local application from the same persisted
        # stores. Preserve the protected credential envelope for this case;
        # losing the session envelope is a separate qualification boundary.
        self.app = create_local_app(
            self.temporary.name,
            secret_store=self.secrets,
            source_capture_factory=_deny_source,
            **server.adapters(),
        )
        return self.app.state.context

    def _restore(self, definition, version, profile, operation_id=None):
        return restores.SavedOdooRestoreFlowTests._run(
            self, definition, version, profile, {}, operation_id=operation_id
        )

    def _recover(self, context, workspace_id):
        actor = context.identity_resolver.resolve({"authenticated": True}).actor
        current = context.queries.get(workspace_id)
        snapshot = context.transfer_execution.current_snapshot(
            current,
            context.queries.get_source_selection(workspace_id),
            context.queries.get_odoo_schema_catalog(workspace_id),
        )
        self.assertIsNotNone(snapshot)
        report = current.transfer_preflight_report
        run = context.execution.current_transfer_run(workspace_id)
        destination = replace(
            transfer_destination_workspace(current),
            intended_models=snapshot.readable_models,
        )
        scope = execution_api_scope(snapshot)
        credential = get_target_credential(
            context.secret_store, current, TargetCredentialRole.DESTINATION_TRANSFER
        )
        self.assertIsNotNone(credential)
        write_identity = context.write_identity_probe(
            destination, credential.secret, scope
        )
        reader = context.readback_reader_factory(destination, credential.secret, scope)
        protected = _protected_values(context, current, actor=actor)
        recovery = context.reconciliation.assess_recovery(
            workspace_id,
            expected_execution_run_id=run.run_id,
            reader=reader,
            actor=actor,
            write_identity=write_identity,
            write_credential_binding_hash=credential.binding_hash,
            protected_values=protected,
        )
        read_identity = context.read_identity_probe(
            destination, credential.secret, snapshot.readable_models
        )
        writer = context.write_executor_factory(destination, credential.secret, scope)
        resumed = context.transfer_execution.resume(
            current,
            snapshot,
            recovery,
            expected_execution_run_id=run.run_id,
            expected_preflight_hash=report.content_hash,
            executor=writer,
            actor=actor,
            read_identity=read_identity,
            credential_binding_hash=credential.binding_hash,
            write_identity=write_identity,
            protected_values=protected,
        )
        self.assertEqual(resumed.run_id, run.run_id)
        self.assertEqual(resumed.status, ExecutionRunStatus.COMPLETED)
        verified = context.reconciliation.reconcile(
            workspace_id,
            expected_execution_run_id=resumed.run_id,
            reader=reader,
            actor=actor,
            write_identity=write_identity,
            write_credential_binding_hash=credential.binding_hash,
            protected_values=protected,
        )
        self.assertEqual(verified.unknown_count + verified.fallout_count, 0)
        return resumed

    def _declare_reset(self, context, workspace_id, profile):
        identity = context.identity_resolver.resolve({"authenticated": True})
        current = context.odoo_database_bindings.current(
            workspace_id,
            base_url=profile.base_url,
            database=profile.database,
            actor=identity.actor,
            capability=Capability.EXPORT_PLAN_EXECUTE,
            scope=identity.organization_scope,
            authorization_receipt=identity.authorization,
        )
        return context.odoo_database_bindings.declare_recreated(
            workspace_id,
            base_url=profile.base_url,
            database=profile.database,
            expected_generation_hash=current.generation_hash,
            operation_id=str(uuid4()),
            reason="Controlled target recreation retaining endpoint and numeric IDs",
            actor=identity.actor,
            scope=identity.organization_scope,
            authorization_receipt=identity.authorization,
        )

    def _assert_joined_recovery(self, major, mode):
        definition, version, schema = aliases.AliasedSavedRestoreFlowTests._capture(
            self, major, mode
        )
        profile = aliases.AliasedSavedRestoreFlowTests._profile(self, definition, mode)
        server = _OfflineDestination(mode, schema)
        context = self._restart(server)
        operation_id = str(uuid4())
        with self.assertRaises(_WorkerStopped):
            self._restore(definition, version, profile, operation_id)
        binding = context.saved_odoo_data.restore_binding_for_operation(
            definition.project_id,
            definition.saved_data_id,
            version.version_number,
            actor=context.identity_resolver.resolve({"authenticated": True}).actor,
            operation_id=operation_id,
        )
        workspace_id = binding.workspace_id
        interrupted = context.execution.current_transfer_run(workspace_id)
        self.assertEqual(interrupted.status, ExecutionRunStatus.RUNNING)
        self.assertGreater(interrupted.in_flight_count, 0)
        records_after_commit = {key: dict(row) for key, row in server.records.items()}
        write_count = len(server.write_batches)
        self.assertEqual(write_count, 1)
        created_ids = tuple(
            identifier
            for (model, identifier), row in server.records.items()
            if model == "res.partner" and row["name"] in {"Alice", "Bob"}
        )
        self.assertEqual(len(created_ids), 2)
        old_binding = context.queries.get(workspace_id).destination_database_binding

        context = self._restart(server)
        self.assertEqual(
            context.execution.current_transfer_run(workspace_id), interrupted
        )
        alternate = aliases.AliasedSavedRestoreFlowTests._profile(
            self, definition, mode
        )
        before_retry = tuple(server.calls)
        for retry_profile, retry_operation in (
            (profile, operation_id),
            (alternate, str(uuid4())),
        ):
            with self.assertRaises(SavedOdooActionError) as stopped:
                self._restore(definition, version, retry_profile, retry_operation)
            self.assertIn(workspace_id, stopped.exception.redirect_url)
        self.assertEqual(tuple(server.calls), before_retry)
        recovered = self._recover(context, workspace_id)
        self.assertEqual(len(server.write_batches), write_count)
        self.assertEqual(server.records, records_after_commit)
        self.assertEqual(
            context.execution.current_transfer_run(workspace_id), recovered
        )
        self.assertEqual(
            context.saved_odoo_data.repository.get_version(
                definition.project_id, definition.saved_data_id, version.version_number
            ).content_hash,
            version.content_hash,
        )

        self._declare_reset(context, workspace_id, profile)
        recreated_id = created_ids[0]
        server.records.clear()
        server.records.update(
            {
                (aliases.REFERENCE, 902): {"name": aliases.DESTINATION_REFERENCE},
                ("res.partner", recreated_id): {
                    "name": "Target only",
                    aliases.RELATION: False,
                },
            }
        )
        server.external_ids.clear()
        context = self._restart(server)
        before_stale = tuple(server.calls)
        with self.assertRaises(OdooDatabaseGenerationConflict):
            self._restore(definition, version, profile, operation_id)
        self.assertEqual(tuple(server.calls), before_stale)
        self.assertEqual(
            context.execution.current_transfer_run(workspace_id), recovered
        )
        current_profile = context.saved_odoo_data.repository.get_restore_profile(
            definition.project_id, definition.saved_data_id, profile.profile_id
        )
        fresh = self._restore(definition, version, current_profile)
        self.assertTrue(fresh.verified)
        self.assertNotEqual(fresh.workspace_id, workspace_id)
        fresh_binding = context.queries.get(
            fresh.workspace_id
        ).destination_database_binding
        self.assertNotEqual(fresh_binding.generation_hash, old_binding.generation_hash)
        self.assertEqual(fresh_binding.scope_hash, old_binding.scope_hash)
        self.assertEqual(
            server.records[("res.partner", recreated_id)]["name"], "Target only"
        )
        restored = {
            row["name"]: row
            for (model, _identifier), row in server.records.items()
            if model == "res.partner" and row["name"] != "Target only"
        }
        self.assertEqual(set(restored), {"Alice", "Bob"})
        self.assertTrue(all(row[aliases.RELATION] == 902 for row in restored.values()))

    def test_joined_interruption_restart_and_recreated_target(self):
        for major, mode in product((19, 20), OdooConnectionMode):
            with self.subTest(major=major, mode=mode):
                # The base capture helper expects a fresh source-capable graph.
                self._assert_joined_recovery(major, mode)
                # Reconstruct the fixture's original app for the next capture.
                self.app = self.client.app


if __name__ == "__main__":
    import unittest

    unittest.main()
