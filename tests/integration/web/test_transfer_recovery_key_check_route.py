"""Qualify explicit lost-destination-key checks against real persisted evidence.

The transport is controlled and only admits the offline saved-restore
destination. No Odoo endpoint is contacted.
"""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.domain.execution.models import ExecutionRunStatus
from impodo.domain.shared.access import Capability
from impodo.domain.workspace.workbench import OdooConnectionMode
from impodo.web.app import create_local_app
from impodo.web.composition.transfer_recovery_session import (
    TRANSFER_RECOVERY_SESSION_KEY,
    TransferRecoveryKeyCheck,
)
from impodo.web.target_credentials import (
    TargetCredentialRemovalReason,
    TargetCredentialRole,
    delete_target_credential,
    get_target_credential,
)
from tests.integration.web import test_aliased_saved_restore_flow as aliases
from tests.integration.web import test_saved_odoo_restore_flow as restores
from tests.integration.web import test_saved_restore_generation_recovery as fixtures
from tests.support.browser_scenarios import (
    POST_HEADERS,
    ProjectSetupBrowserTestCase,
    _csrf,
    _wait_for_load,
)
from tests.support.database_probe import count_duckdb_statements
from tests.support.identity import MutableLocalRequestIdentityResolver


def _checked_session(client):
    # Only this fixture's own randomly isolated browser signs with this test
    # secret. Inspect the exact payload to prove it does not contain raw keys.
    raw = TimestampSigner("recovery-session-secret").unsign(
        client.cookies["impodo_session"]
    )
    decoded = json.loads(base64.b64decode(raw))
    payload = decoded[TRANSFER_RECOVERY_SESSION_KEY]
    checked = TransferRecoveryKeyCheck.from_session(payload)
    assert checked is not None
    return checked, payload


def _require_no_local_owner():
    if getattr(_read_databases, "connections", None):
        raise AssertionError("Odoo transport cannot retain local owners")


class _CheckedWriter(fixtures._CommitThenInterrupt):
    def find_ids(self, model, domain):
        _require_no_local_owner()
        return super().find_ids(model, domain)

    def read_ids(self, model, identifiers, fields):
        _require_no_local_owner()
        return super().read_ids(model, identifiers, fields)

    def read_external_ids(self, external_ids):
        _require_no_local_owner()
        return super().read_external_ids(external_ids)

    def create_rows(self, model, values):
        _require_no_local_owner()
        return super().create_rows(model, values)

    def load_create_rows(self, model, values, external_ids):
        _require_no_local_owner()
        return super().load_create_rows(model, values, external_ids)


class _BeforeCommitWriter(_CheckedWriter):
    def _stop_unapplied(self):
        if self.server.interrupt:
            self.server.interrupt = False
            raise fixtures._WorkerStopped("Fixture lost the request before commit")

    def create_rows(self, model, values):
        self._stop_unapplied()
        return super().create_rows(model, values)

    def load_create_rows(self, model, values, external_ids):
        self._stop_unapplied()
        return super().load_create_rows(model, values, external_ids)


class _MeasuredDestination(fixtures._OfflineDestination):
    def __init__(self, mode, schema, *, pending):
        super().__init__(mode, schema)
        self.pending = pending

    def _admit(self, workspace, key, action):
        _require_no_local_owner()
        # Both fictional keys intentionally authenticate the same Odoo
        # principal. The replacement is genuinely different secret material.
        return super()._admit(
            workspace, "destination-only-key" if key == "replacement-only-key" else key,
            action,
        )

    def writer(self, workspace, key, scope):
        target = self._admit(workspace, key, "writer")
        writer = _BeforeCommitWriter if self.pending else _CheckedWriter
        return writer(self, target, scope)

    def readback(self, workspace, key, scope):
        target = self._admit(workspace, key, "readback")
        return _CheckedWriter(self, target, scope)


class TransferRecoveryKeyCheckRouteTests(ProjectSetupBrowserTestCase):
    def _assert_key_check(self, major, mode, *, resume=True, pending=False):
        definition, version, schema = aliases.AliasedSavedRestoreFlowTests._capture(
            self, major, mode
        )
        profile = aliases.AliasedSavedRestoreFlowTests._profile(self, definition, mode)
        server = _MeasuredDestination(mode, schema, pending=pending)
        context = fixtures.SavedRestoreGenerationRecoveryTests._restart(self, server)
        operation = str(uuid4())
        with self.assertRaises(fixtures._WorkerStopped):
            restores.SavedOdooRestoreFlowTests._run(
                self, definition, version, profile, {}, operation_id=operation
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
        state = context.queries.get(workspace_id)
        run = context.execution.current_transfer_run(workspace_id)
        self.assertEqual(run.status, ExecutionRunStatus.RUNNING)
        self.assertGreater(run.in_flight_count, 0)
        identity = MutableLocalRequestIdentityResolver(actor)
        app = create_local_app(
            self.temporary.name,
            launch_token="recovery-launch-secret",
            session_secret="recovery-session-secret",
            request_identity_resolver=identity,
            secret_store=self.secrets,
            source_capture_factory=fixtures._deny_source,
            **server.adapters(),
        )
        context = app.state.context
        old_key = get_target_credential(
            context.secret_store, state, TargetCredentialRole.DESTINATION_TRANSFER
        )
        self.assertIsNotNone(old_key)
        original_vault = dict(self.secrets.values)
        original_calls = tuple(server.calls)
        original_writes = tuple(server.write_batches)
        original_rows = {key: dict(row) for key, row in server.records.items()}
        outcome_url = f"/workspaces/{workspace_id}/transfer-load/outcome"
        check_url = f"/workspaces/{workspace_id}/transfer-load/recovery/check"
        recover_url = f"/workspaces/{workspace_id}/transfer-load/recover"
        with TestClient(app) as client:
            client.headers.update(POST_HEADERS)
            self.assertEqual(
                client.get(
                    "/launch?token=recovery-launch-secret", follow_redirects=False
                ).status_code,
                303,
            )
            outcome = client.get(outcome_url)
            self.assertEqual(outcome.status_code, 200, outcome.text[:500])
            self.assertIn("Assess and resume interrupted transfer", outcome.text)
            self.assertNotIn("Check recovery key", outcome.text)
            recovery_form = {
                "csrf_token": _csrf(outcome.text),
                "revision": str(state.revision),
                "execution_run_id": run.run_id,
                "snapshot_hash": run.snapshot_hash,
                "preflight_hash": state.transfer_preflight_report.content_hash,
            }
            key_form = {**recovery_form, "transfer_api_key": "replacement-only-key"}

            # Never disable a valid original credential, even after a submitted
            # explicit check. No Odoo read or new destination generation.
            rejected = client.post(check_url, data=key_form)
            self.assertEqual(rejected.status_code, 422, rejected.text[:1000])
            self.assertEqual(tuple(server.calls), original_calls)
            self.assertEqual(self.secrets.values, original_vault)

            delete_target_credential(
                context.secret_store,
                state,
                TargetCredentialRole.DESTINATION_TRANSFER,
                reason=TargetCredentialRemovalReason.USER_REQUESTED,
            )
            missing_vault = dict(self.secrets.values)
            missing = client.get(outcome_url)
            self.assertIn("Check recovery key", missing.text)
            self.assertIn('name="transfer_api_key"', missing.text)
            self.assertNotIn("Assess and resume interrupted transfer", missing.text)
            self.assertNotIn(
                "transfer-destination#destination-connection", missing.text
            )

            for invalid in (
                {**key_form, "csrf_token": "invalid"},
                {**key_form, "revision": str(state.revision + 1)},
                {**key_form, "execution_run_id": str(uuid4())},
                {**key_form, "preflight_hash": "sha256:" + "0" * 64},
            ):
                with self.subTest(
                    invalid=tuple(
                        key for key in invalid if invalid[key] != key_form[key]
                    )
                ):
                    self.assertIn(
                        client.post(check_url, data=invalid).status_code, (403, 422)
                    )
            self.assertEqual(
                client.post(
                    check_url,
                    data={**key_form, "transfer_api_key": ["first", "second"]},
                ).status_code,
                422,
            )
            identity.actor = replace(
                actor, capabilities=frozenset({Capability.PROJECT_VIEW})
            )
            denied = client.post(check_url, data=key_form)
            self.assertEqual(denied.status_code, 403)
            identity.actor = actor
            self.assertEqual(self.secrets.values, missing_vault)
            self.assertEqual(tuple(server.calls), original_calls)

            # A live but changed user/permissions cannot authorize key storage.
            probe = context.read_identity_probe
            with patch.object(
                context,
                "read_identity_probe",
                side_effect=lambda *args: replace(
                    probe(*args), principal_hash="sha256:" + "0" * 64
                ),
            ):
                drift = client.post(check_url, data=key_form)
            self.assertEqual(drift.status_code, 422)
            self.assertEqual(self.secrets.values, missing_vault)
            calls_before_check = len(server.calls)

            checked = client.post(check_url, data=key_form, follow_redirects=False)
            self.assertEqual(checked.status_code, 303, checked.text[:500])
            self.assertEqual(checked.headers["location"], outcome_url)
            replacement = get_target_credential(
                context.secret_store, state, TargetCredentialRole.DESTINATION_TRANSFER
            )
            self.assertIsNotNone(replacement)
            self.assertNotEqual(replacement.binding_hash, old_key.binding_hash)
            self.assertNotEqual(replacement.secret, old_key.secret)
            self.assertNotEqual(self.secrets.values, missing_vault)
            self.assertEqual(
                {action for action, _ in server.calls[calls_before_check:]},
                {"metadata", "read_identity", "write_identity", "readback"},
            )
            self.assertTrue(
                context.workspace_states.repository.has_audit_event(
                    workspace_id, "ODOO_DESTINATION_TRANSFER_RECOVERY_KEY_CHECKED"
                )
            )
            self.assertEqual(context.queries.get(workspace_id), state)
            self.assertEqual(context.execution.current_transfer_run(workspace_id), run)
            self.assertIsNone(context.reconciliation.current(workspace_id))
            checked_page = client.get(outcome_url)
            self.assertIn("Replacement key checked", checked_page.text)
            self.assertIn("0 confirmed" if pending else "2 confirmed", checked_page.text)
            self.assertIn("2 waiting" if pending else "0 waiting", checked_page.text)
            self.assertIn("does not approve resuming", checked_page.text)
            self.assertIn("Confirm and resume original transfer", checked_page.text)
            self.assertNotIn(
                "Assess and resume interrupted transfer", checked_page.text
            )
            self.assertNotIn("destination-only-key", checked_page.text)
            self.assertNotIn("replacement-only-key", checked_page.text)
            first_check, payload = _checked_session(client)
            self.assertNotIn("destination-only-key", json.dumps(payload))
            self.assertNotIn("replacement-only-key", json.dumps(payload))
            self.assertEqual(first_check.execution_run_id, run.run_id)
            self.assertIsNone(
                TransferRecoveryKeyCheck.from_session(
                    {**payload, "confirmed_count": True}
                )
            )
            after_check_calls = tuple(server.calls)
            after_check_vault = dict(self.secrets.values)
            self.assertEqual(
                client.post(recover_url, data=recovery_form).status_code, 422
            )
            self.assertEqual(client.post(check_url, data=key_form).status_code, 422)
            self.assertEqual(tuple(server.calls), after_check_calls)
            self.assertEqual(self.secrets.values, after_check_vault)

        # A signed session may expire; rechecking the stored replacement
        # requires no key submission and retains its exact vault binding.
        reopened = create_local_app(
            self.temporary.name,
            launch_token="recovery-relaunch-secret",
            session_secret="recovery-session-secret",
            request_identity_resolver=identity,
            secret_store=self.secrets,
            source_capture_factory=fixtures._deny_source,
            **server.adapters(),
        )
        context = reopened.state.context
        with TestClient(reopened) as client:
            client.headers.update(POST_HEADERS)
            self.assertEqual(
                client.get(
                    "/launch?token=recovery-relaunch-secret", follow_redirects=False
                ).status_code,
                303,
            )
            recheck_page = client.get(outcome_url)
            self.assertIn("Check recovery key", recheck_page.text)
            self.assertNotIn('name="transfer_api_key"', recheck_page.text)
            recheck_form = {**recovery_form, "csrf_token": _csrf(recheck_page.text)}
            self.assertEqual(
                client.post(
                    check_url, data=recheck_form, follow_redirects=False
                ).status_code,
                303,
            )
            self.assertEqual(self.secrets.values, after_check_vault)
            self.assertIn("Replacement key checked", client.get(outcome_url).text)
            second_check, _ = _checked_session(client)
            self.assertNotEqual(first_check.check_id, second_check.check_id)
            self.assertEqual(first_check.authority_hash, second_check.authority_hash)
            self.assertEqual(
                first_check.metadata_contract_hash, second_check.metadata_contract_hash
            )
            self.assertEqual(
                first_check.readback_contract_hash, second_check.readback_contract_hash
            )
            self.assertEqual(
                first_check.recovery_decision_hash, second_check.recovery_decision_hash
            )
            confirmation = {
                **recheck_form,
                "recovery_check_id": second_check.check_id,
                "recovery_receipt_hash": second_check.receipt_hash,
                "confirm_replacement": "on",
            }
            if resume:
                original = tuple(server.calls)
                for invalid in (
                    {**confirmation, "confirm_replacement": ""},
                    {**confirmation, "recovery_check_id": first_check.check_id},
                    {**confirmation, "recovery_receipt_hash": "sha256:" + "0" * 64},
                    {**confirmation, "revision": str(state.revision + 1)},
                    {**confirmation, "preflight_hash": "sha256:" + "0" * 64},
                ):
                    self.assertEqual(client.post(recover_url, data=invalid).status_code, 422)
                identity.actor = replace(actor, identity=replace(actor.identity, subject_id="different-operator"))
                self.assertIn(client.post(recover_url, data=confirmation).status_code, (403, 404, 422))
                identity.actor = actor
                self.assertEqual(tuple(server.calls), original)
                self.assertEqual(context.execution.current_transfer_run(workspace_id), run)
                self.assertEqual(tuple(server.write_batches), original_writes)
                # The exact checked vault generation must still be present.
                self.secrets.values.clear()
                self.secrets.values.update(original_vault)
                self.assertEqual(client.post(recover_url, data=confirmation).status_code, 422)
                self.secrets.values.clear()
                self.secrets.values.update(after_check_vault)
                # Replacement evidence may be rechecked without raw key input.
                self.assertEqual(client.post(check_url, data=recheck_form, follow_redirects=False).status_code, 303)
                current_check, _ = _checked_session(client)
                confirmation.update(
                    recovery_check_id=current_check.check_id,
                    recovery_receipt_hash=current_check.receipt_hash,
                )
                if major == 20 and mode is OdooConnectionMode.LOCAL:
                    native_reader = context.destination_match_reader

                    def changed_metadata(*args, **kwargs):
                        metadata, records = native_reader(*args, **kwargs)
                        return replace(metadata, models={
                            name: replace(model, description="Changed after review")
                            for name, model in metadata.models.items()
                        }, content_hash=None), records

                    with patch.object(context, "destination_match_reader", side_effect=changed_metadata):
                        drift = client.post(recover_url, data=confirmation, follow_redirects=False)
                        self.assertEqual(drift.status_code, 303, drift.text[:500])
                        drift_result = _wait_for_load(client, drift.headers["location"], timeout=120)
                    self.assertEqual(drift_result["status"], "FAILED", drift_result)
                    self.assertEqual(context.execution.current_transfer_run(workspace_id), run)
                    self.assertEqual(tuple(server.write_batches), original_writes)
                    self.assertEqual(client.post(check_url, data=recheck_form, follow_redirects=False).status_code, 303)
                    current_check, _ = _checked_session(client)
                    confirmation.update(
                        recovery_check_id=current_check.check_id,
                        recovery_receipt_hash=current_check.receipt_hash,
                    )
                    # A peer recovery can settle the uncertain rows between
                    # admission and publication. The transaction must refuse
                    # the old confirmed journal, not overwrite those receipts.
                    journal = context.execution.journal
                    native_record = journal.record_recovery

                    def peer_settlement(workspace, run_id, rows, *, actor, **kwargs):
                        native_record(workspace, run_id, rows, actor=actor)
                        return native_record(workspace, run_id, rows, actor=actor, **kwargs)

                    with patch.object(journal, "record_recovery", side_effect=peer_settlement):
                        raced = client.post(recover_url, data=confirmation, follow_redirects=False)
                        self.assertEqual(raced.status_code, 303, raced.text[:500])
                        raced_result = _wait_for_load(client, raced.headers["location"], timeout=120)
                    self.assertEqual(raced_result["status"], "FAILED", raced_result)
                    self.assertFalse(context.workspace_states.repository.has_audit_event(
                        workspace_id, "ODOO_DESTINATION_TRANSFER_RECOVERY_CONFIRMED"
                    ))
                    self.assertEqual(tuple(server.write_batches), original_writes)
                    self.assertEqual(client.post(check_url, data=recheck_form, follow_redirects=False).status_code, 303)
                    current_check, _ = _checked_session(client)
                    confirmation.update(
                        recovery_check_id=current_check.check_id,
                        recovery_receipt_hash=current_check.receipt_hash,
                    )
                submitted, finished = self._measured_resume(
                    client, context, recover_url, confirmation, major, mode, pending,
                )
                self.assertEqual(submitted.status_code, 303, submitted.text[:500])
                self.assertEqual(finished["status"], "SUCCEEDED", finished)
                self.assertTrue(finished["verification_complete"], finished)
                final = context.execution.current_transfer_run(workspace_id)
                self.assertEqual(final.run_id, run.run_id)
                self.assertEqual(final.status, ExecutionRunStatus.COMPLETED)
                self.assertEqual(final.write_credential_binding_hash, run.write_credential_binding_hash)
                verification = context.reconciliation.current(workspace_id)
                self.assertEqual(verification.fallout_count + verification.unknown_count, 0)
                self.assertTrue(context.workspace_states.repository.has_audit_event(
                    workspace_id, "ODOO_DESTINATION_TRANSFER_RECOVERY_CONFIRMED"
                ))
                if pending:
                    self.assertEqual(len(server.write_batches), len(original_writes) + 1)
                    self.assertEqual(len(server.records), len(original_rows) + 2)
                else:
                    self.assertEqual(tuple(server.write_batches), original_writes)
                    self.assertEqual(server.records, original_rows)
                # Even an exact previously submitted confirmation is not
                # authority for a completed journal.
                after_resume = tuple(server.calls)
                self.assertEqual(client.post(recover_url, data=confirmation).status_code, 422)
                self.assertEqual(tuple(server.calls), after_resume)
                self.assertEqual(self.secrets.values, after_check_vault)
                return
            fixtures.SavedRestoreGenerationRecoveryTests._declare_reset(
                self, context, workspace_id, profile
            )
            reset_calls = tuple(server.calls)
            self.assertNotIn("Replacement key checked", client.get(outcome_url).text)
            self.assertEqual(client.post(check_url, data=recheck_form).status_code, 422)
            self.assertEqual(client.post(recover_url, data=confirmation).status_code, 422)
            self.assertEqual(tuple(server.calls), reset_calls)

        self.assertEqual(self.secrets.values, after_check_vault)
        self.assertEqual(tuple(server.write_batches), original_writes)
        self.assertEqual(server.records, original_rows)
        self.assertEqual(context.execution.current_transfer_run(workspace_id), run)

    def _measured_resume(self, client, context, url, form, major, mode, pending):
        """Measure submission and worker independently, without polling SQL during work."""
        release_worker = Event()
        work_done = Event()
        worker_metrics = []
        enqueue = context.load_jobs.enqueue

        def measured_enqueue(*args, work, **kwargs):
            def measured_work(*work_args):
                if not release_worker.wait(30):
                    raise AssertionError("Recovery measurement submission did not finish")
                try:
                    with (
                        collect_duckdb_request_timings() as timings,
                        count_duckdb_statements() as statements,
                    ):
                        result = work(*work_args)
                    worker_metrics.append(
                        (timings.connection_count, timings.schema_check_count,
                         len(statements), timings.lock_retry_count)
                    )
                    return result
                finally:
                    work_done.set()

            return enqueue(*args, work=measured_work, **kwargs)

        try:
            with patch.object(context.load_jobs, "enqueue", side_effect=measured_enqueue):
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as statements,
                ):
                    submitted = client.post(url, data=form, follow_redirects=False)
                submission = (
                    timings.connection_count, timings.schema_check_count,
                    len(statements), timings.lock_retry_count,
                )
                self.assertEqual(submitted.status_code, 303, submitted.text[:500])
        finally:
            release_worker.set()
        self.assertTrue(work_done.wait(120), "Replacement recovery worker did not complete")
        finished = _wait_for_load(client, submitted.headers["location"], timeout=120)
        print(f"replacement recovery {major}/{mode.value} pending={pending}: "
              f"submit={submission} worker={worker_metrics}")
        self.assertEqual(len(worker_metrics), 1, finished)
        # The measured route is 6 connections/5 schema checks/120 statements;
        # the grouped worker was 89/87/986 on the absent-create fixture and
        # previously 239/187/1356. Preserve modest headroom for other majors
        # and modes while preventing a return to per-read local owners.
        for phase, actual, budget in (
            ("submission", submission, (7, 6, 132, 0)),
            ("worker", worker_metrics[0], (100, 100, 1100, 0)),
        ):
            for metric, value, ceiling in zip(
                ("connections", "schema checks", "SQL statements", "lock retries"),
                actual,
                budget,
                strict=True,
            ):
                self.assertLessEqual(value, ceiling, f"{phase}: {metric}")
        return submitted, finished

    def test_odoo19_local_replacement_resumes_proven_absent_rows(self):
        self._assert_key_check(19, OdooConnectionMode.LOCAL, pending=True)

    def test_odoo19_remote_replacement_retains_lost_reply_receipts(self):
        self._assert_key_check(19, OdooConnectionMode.REMOTE)

    def test_odoo20_local_replacement_rechecks_live_contract_and_lost_reply(self):
        self._assert_key_check(20, OdooConnectionMode.LOCAL)

    def test_odoo20_remote_replacement_resumes_proven_absent_rows(self):
        self._assert_key_check(20, OdooConnectionMode.REMOTE, pending=True)

    def test_declared_reset_invalidates_checked_replacement_confirmation(self):
        self._assert_key_check(20, OdooConnectionMode.LOCAL, resume=False)
