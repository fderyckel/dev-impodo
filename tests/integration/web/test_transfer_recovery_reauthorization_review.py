"""Check a lost destination session key without granting resumed-write authority."""

from __future__ import annotations

from dataclasses import replace
from itertools import product
from uuid import uuid4

from impodo.domain.execution.models import ExecutionRunStatus
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import OdooConnectionMode
from impodo.web.composition.transfer_recovery_review import check_transfer_recovery
from impodo.web.target_credentials import (
    TargetCredentialRemovalReason,
    TargetCredentialRole,
    delete_target_credential,
    get_target_credential,
    store_target_credential,
)
from tests.integration.web import test_aliased_saved_restore_flow as aliases
from tests.integration.web import test_saved_odoo_restore_flow as restores
from tests.integration.web import test_saved_restore_generation_recovery as fixtures
from tests.support.browser_scenarios import ProjectSetupBrowserTestCase


class TransferRecoveryReauthorizationReviewTests(ProjectSetupBrowserTestCase):
    def _check(self, context, state, run):
        return check_transfer_recovery(
            context,
            state.workspace_id,
            actor=context.identity_resolver.resolve({"authenticated": True}).actor,
            expected_revision=state.revision,
            expected_run_id=run.run_id,
            expected_snapshot_hash=run.snapshot_hash,
            expected_preflight_hash=state.transfer_preflight_report.content_hash,
            submitted_key="destination-only-key",
        )

    def _assert_check(self, major, mode):
        definition, version, schema = aliases.AliasedSavedRestoreFlowTests._capture(
            self, major, mode
        )
        profile = aliases.AliasedSavedRestoreFlowTests._profile(self, definition, mode)
        server = fixtures._OfflineDestination(mode, schema)
        context = fixtures.SavedRestoreGenerationRecoveryTests._restart(self, server)
        operation = str(uuid4())
        with self.assertRaises(fixtures._WorkerStopped):
            restores.SavedOdooRestoreFlowTests._run(
                self,
                definition,
                version,
                profile,
                {},
                operation_id=operation,
            )
        actor = context.identity_resolver.resolve({"authenticated": True}).actor
        binding = context.saved_odoo_data.restore_binding_for_operation(
            definition.project_id,
            definition.saved_data_id,
            version.version_number,
            actor=actor,
            operation_id=operation,
        )
        workspace_id = binding.workspace_id
        run = context.execution.current_transfer_run(workspace_id)
        self.assertEqual(run.status, ExecutionRunStatus.RUNNING)
        self.assertGreater(run.in_flight_count, 0)
        state = context.queries.get(workspace_id)
        old_key = get_target_credential(
            context.secret_store, state, TargetCredentialRole.DESTINATION_TRANSFER
        )
        self.assertIsNotNone(old_key)
        delete_target_credential(
            context.secret_store,
            state,
            TargetCredentialRole.DESTINATION_TRANSFER,
            reason=TargetCredentialRemovalReason.USER_REQUESTED,
        )
        context = fixtures.SavedRestoreGenerationRecoveryTests._restart(self, server)
        original_rows = {key: dict(row) for key, row in server.records.items()}
        original_writes = tuple(server.write_batches)
        original_vault = dict(self.secrets.values)
        original_state = context.queries.get(workspace_id)
        calls_before = len(server.calls)
        checked = self._check(context, original_state, run)
        self.assertFalse(checked.authorizes_resume)
        self.assertEqual(checked.execution_run_id, run.run_id)
        self.assertEqual(checked.snapshot_hash, run.snapshot_hash)
        self.assertEqual(
            checked.preflight_hash, state.transfer_preflight_report.content_hash
        )
        self.assertEqual(checked.original_credential_binding_hash, old_key.binding_hash)
        self.assertNotEqual(
            checked.proposed_credential_binding_hash, old_key.binding_hash
        )
        self.assertEqual(
            checked.database_generation_hash,
            state.destination_database_binding.generation_hash,
        )
        self.assertEqual(checked.confirmed_count, 2)
        self.assertEqual(checked.waiting_count, 0)
        self.assertEqual(repr(checked), "<TransferRecoveryReview protected>")
        self.assertEqual(self.secrets.values, original_vault)
        self.assertIsNone(
            get_target_credential(
                context.secret_store, state, TargetCredentialRole.DESTINATION_TRANSFER
            )
        )
        self.assertEqual(context.execution.current_transfer_run(workspace_id), run)
        self.assertIsNone(context.reconciliation.current(workspace_id))
        self.assertEqual(context.queries.get(workspace_id), original_state)
        self.assertEqual(tuple(server.write_batches), original_writes)
        self.assertEqual(server.records, original_rows)
        actions = {action for action, _ in server.calls[calls_before:]}
        self.assertEqual(
            actions, {"metadata", "read_identity", "write_identity", "readback"}
        )
        before_stale = tuple(server.calls)
        with self.assertRaisesRegex(WorkspaceError, "changed before recovery"):
            self._check(
                context,
                replace(original_state, revision=original_state.revision + 1),
                run,
            )
        self.assertEqual(tuple(server.calls), before_stale)
        # A changed relationship declaration cannot be accepted just because
        # the new key reports the original principal and permission hashes.
        server.schema = replace(
            schema,
            models=tuple(
                replace(
                    model,
                    fields=tuple(
                        replace(field, relation="x.other_reference")
                        if field.name == aliases.RELATION
                        else field
                        for field in model.fields
                    ),
                )
                if model.name == "res.partner"
                else model
                for model in schema.models
            ),
        )
        before_drift = len(server.calls)
        with self.assertRaisesRegex(WorkspaceError, "qualify the reviewed field"):
            self._check(context, original_state, run)
        self.assertNotIn(
            "readback", {action for action, _ in server.calls[before_drift:]}
        )
        self.assertEqual(self.secrets.values, original_vault)
        self.assertEqual(context.execution.current_transfer_run(workspace_id), run)
        server.schema = schema

        # Merely replacing the key cannot bypass the old journal's frozen
        # binding. The review check explicitly did not authorize such a resume.
        store_target_credential(
            context.secret_store,
            state,
            TargetCredentialRole.DESTINATION_TRANSFER,
            "destination-only-key",
            persistent=False,
        )
        with self.assertRaisesRegex(WorkspaceError, "read key.*changed"):
            fixtures.SavedRestoreGenerationRecoveryTests._recover(
                self, context, workspace_id
            )
        self.assertEqual(context.execution.current_transfer_run(workspace_id), run)
        self.assertEqual(tuple(server.write_batches), original_writes)
        self.assertEqual(server.records, original_rows)
        fixtures.SavedRestoreGenerationRecoveryTests._declare_reset(
            self, context, workspace_id, profile
        )
        before_reset_retry = tuple(server.calls)
        with self.assertRaises(WorkspaceError):
            self._check(context, original_state, run)
        self.assertEqual(tuple(server.calls), before_reset_retry)
        self.assertEqual(context.execution.current_transfer_run(workspace_id), run)

    def test_rejected_session_key_replacement_remains_read_only(self):
        for major, mode in product((19, 20), OdooConnectionMode):
            with self.subTest(major=major, mode=mode):
                self._assert_check(major, mode)
                self.app = self.client.app


if __name__ == "__main__":
    import unittest

    unittest.main()
