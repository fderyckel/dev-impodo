"""Use real protected compiled groups and the existing native access probes."""

from __future__ import annotations

import json
import unittest
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.company_group_execution_repository import (
    DuckDbCompanyGroupExecutionRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_group_native_probe import (
    Json2CompanyNativeProbeGateway,
)
from impodo.application.data_version.company_group_execution_service import (
    CompanyGroupExecutionService,
)
from impodo.domain.cutover.models import MigrationCutoverError
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import Actor, AuthorizationError, Capability
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_group_preflight as fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupExecutionTests(unittest.TestCase):
    def test_exact_original_group_native_reservation(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture, runtime, compiled, args = fixtures.compiled_group_fixture(
                    self, major, mode
                )
                params = (fixture.inputs, fixture.mapping)
                check = runtime.approvals.check_and_record(
                    *params, **args, operation_id=str(uuid4())
                )
                confirmation = {
                    **args,
                    "preflight_operation_id": check.request.operation_id,
                    "expected_preflight_hash": check.content_hash,
                }
                approved = runtime.approvals.approve(*params, **confirmation)
                project_id = check.request.owner.project_id
                no_execution = runtime.execution.current_status(project_id, **args)
                self.assertIsNone(no_execution.stage)
                self.assertIsNone(no_execution.approval_hash)
                self.assertEqual(no_execution.total_children, 0)
                with self.assertRaises(AuthorizationError):
                    runtime.execution.current_status(
                        project_id,
                        **{**args, "actor": Actor(args["actor"].identity, frozenset({Capability.PROJECT_VIEW}))},
                    )
                with self.assertRaises(MigrationConflictError):
                    runtime.execution.current_status(
                        project_id, **{**args, "expected_draft_revision": 2},
                    )

                def transport(url, headers, body, timeout, method, fixture=fixture):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    payload = json.loads(body) if body else {}
                    if (
                        url.endswith("/has_access")
                        and payload.get("operation") == "write"
                    ):
                        return 200, True
                    return fixture.transport(url, headers, body, timeout, method)

                repository = DuckDbCompanyGroupExecutionRepository(
                    runtime.approvals._repository
                )
                service = CompanyGroupExecutionService(
                    fixture.access,
                    fixture.admission_service,
                    runtime.drafts,
                    runtime.approvals._compiled,
                    runtime.preflight,
                    runtime.approvals,
                    repository,
                    Json2CompanyNativeProbeGateway(transport=transport),
                    local_operation=run_local_operation_sync,
                )
                if (major, mode) == ("20.0", "LOCAL"):
                    # The lighter initial consent read must not defer protected
                    # artifact authentication until after any native access.
                    reference = compiled.artifacts[0]
                    key = fixture.project_evidence.artifact_storage_key(
                        project_id, artifact_kind="odoo-company-compiled-drafts",
                        artifact_id=reference.artifact_id,
                        logical_hash=reference.logical_hash,
                    )
                    artifact = fixture.project_evidence._path(key)
                    original = artifact.read_bytes()
                    before = tuple(fixture.transport.calls)
                    try:
                        artifact.write_bytes(original + b"changed")
                        with self.assertRaises(MigrationCutoverError):
                            service.prepare(
                                *params, **confirmation,
                                expected_approval_hash=approved.content_hash,
                            )
                    finally:
                        artifact.write_bytes(original)
                    self.assertEqual(tuple(fixture.transport.calls), before)
                prepared = service.prepare(
                    *params,
                    **confirmation,
                    expected_approval_hash=approved.content_hash,
                )
                intent = fixture.foundation.get_operation_intent(
                    prepared.request.operation_id
                )
                self.assertIs(
                    intent.kind, MigrationOperationKind.COMPANY_GROUP_EXECUTION
                )
                self.assertIs(intent.state, MigrationOperationState.PENDING)
                self.assertEqual(len(prepared.children), len(compiled.request.children))
                self.assertGreater(
                    sum(child.claim.update_count for child in prepared.children), 0
                )
                before_status = tuple(fixture.transport.calls)
                reserved = service.current_status(project_id, **args)
                self.assertEqual(reserved.stage, "INTENT_RESERVED")
                self.assertEqual(reserved.approval_hash, approved.content_hash)
                self.assertEqual(reserved.total_children, sum(
                    bool(child.claim.update_count) for child in prepared.children
                ))
                self.assertEqual(reserved.verified_children, 0)
                # An expired original reservation is visible, but its
                # historical consent grants neither a new check nor new write.
                with patch.object(
                    runtime.approvals._repository, "_clock", return_value=check.expires_at,
                ):
                    self.assertEqual(service.current_status(project_id, **args), reserved)
                self.assertEqual(tuple(fixture.transport.calls), before_status)
                replay = service.prepare(
                    *params,
                    **confirmation,
                    expected_approval_hash=approved.content_hash,
                )
                self.assertEqual(prepared.request, replay.request)
                with self.assertRaises(MigrationConflictError):
                    runtime.approvals.check_and_record(
                        *params, **args, operation_id=str(uuid4())
                    )

    def test_native_dispatch_and_lost_reply_recover_original_child_journals(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                self._native_dispatch_case(
                    major, mode, lost_reply=(major, mode) == ("19.0", "REMOTE")
                )

    def _native_dispatch_case(self, major, mode, *, lost_reply):
        from impodo.adapters.duckdb.company_group_execution_journal import (
            DuckDbCompanyGroupExecutionJournal,
        )
        from impodo.application.data_version.company_group_native_dispatch import (
            CompanyGroupNativeDispatcher,
        )

        fixture, runtime, _compiled, args = fixtures.compiled_group_fixture(
            self, major, mode
        )
        params = (fixture.inputs, fixture.mapping)
        check = runtime.approvals.check_and_record(
            *params, **args, operation_id=str(uuid4())
        )
        confirmation = {
            **args,
            "preflight_operation_id": check.request.operation_id,
            "expected_preflight_hash": check.content_hash,
        }
        approved = runtime.approvals.approve(*params, **confirmation)
        writes = []
        source_calls = tuple(fixture.source_fake.calls)

        def transport(url, headers, body, timeout, method):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            payload = json.loads(body) if body else {}
            if url.endswith("/has_access") and payload.get("operation") == "write":
                return 200, True
            if url.endswith("/write"):
                company = payload["context"]["allowed_company_ids"][0]
                model = url.split("/")[-2]
                rows = fixture.transport.rows[company][model]
                for row in rows:
                    if row["id"] in payload["ids"]:
                        row.update(payload["vals"])
                writes.append((company, model, payload["ids"]))
                # The server applied the exact update but the receipt was lost.
                return 200, None if lost_reply else True
            return fixture.transport(url, headers, body, timeout, method)

        def dispatcher(runtime):
            repository = DuckDbCompanyGroupExecutionRepository(
                runtime.approvals._repository
            )
            gateway = Json2CompanyNativeProbeGateway(transport=transport)
            service = CompanyGroupExecutionService(
                fixture.access,
                fixture.admission_service,
                runtime.drafts,
                runtime.approvals._compiled,
                runtime.preflight,
                runtime.approvals,
                repository,
                gateway,
                local_operation=run_local_operation_sync,
            )
            journal = DuckDbCompanyGroupExecutionJournal(
                repository, fixture.state_reader
            )
            return CompanyGroupNativeDispatcher(
                service,
                repository,
                journal,
                fixture.admission_service,
                gateway,
                local_operation=run_local_operation_sync,
            ), journal

        dispatch, journal = dispatcher(runtime)
        if (major, mode) == ("20.0", "LOCAL"):
            target = fixture.transport.rows[4][fixture.source_fake.model][0]
            previous = target["x_setting"]
            target["x_setting"] = "Changed after approval"
            with self.assertRaises(MigrationConflictError):
                dispatch.execute(
                    *params,
                    **confirmation,
                    expected_approval_hash=approved.content_hash,
                )
            self.assertFalse(writes)
            target["x_setting"] = previous
        with (
            collect_duckdb_request_timings() as timing,
            count_duckdb_statements() as statements,
        ):
            result = dispatch.execute(
                *params, **confirmation, expected_approval_hash=approved.content_hash
            )
        self.assertEqual(timing.lock_retry_count, 0)
        self.assertLessEqual(timing.connection_count, 61 if lost_reply else 117)
        self.assertLessEqual(timing.schema_check_count, 57 if lost_reply else 105)
        self.assertLessEqual(len(statements), 699 if lost_reply else 1231)
        print(
            "group-native-dispatch",
            major,
            mode,
            timing.connection_count,
            timing.schema_check_count,
            len(statements),
            len(writes),
        )
        if not lost_reply:
            self.assertTrue(result.complete, result)
            self.assertEqual(
                len(writes),
                sum(child.update_count for child in result.request.children),
            )
            self.assertIs(
                fixture.foundation.get_operation_intent(
                    result.request.operation_id
                ).state,
                MigrationOperationState.COMMITTED,
            )
        else:
            self.assertEqual(len(writes), 1)
            self.assertEqual(len(result.children), 1)
            self.assertEqual(result.children[0].run.status.value, "OUTCOME_UNKNOWN")
            self.assertEqual(result.children[0].verification.status.value, "VERIFIED")
        for child in result.children:
            self.assertEqual(journal.get_run(child.claim), child.run)
        original_writes = list(writes)
        project_id = check.request.owner.project_id
        status_calls = tuple(fixture.transport.calls)
        intent = fixture.foundation.get_operation_intent(result.request.operation_id)
        with (
            collect_duckdb_request_timings() as status_timing,
            count_duckdb_statements() as status_sql,
            patch.object(runtime.approvals._compiled, "reopen", side_effect=AssertionError("protected plan scan")),
        ):
            status = dispatch.current_status(project_id, **args)
        self.assertEqual(status.stage, intent.stage)
        self.assertEqual(status.approval_hash, approved.content_hash)
        self.assertEqual(status.total_children, sum(bool(child.update_count) for child in result.request.children))
        self.assertEqual(status.verified_children, len(result.children))
        self.assertEqual(status_timing.lock_retry_count, 0)
        self.assertEqual(status_timing.connection_count, 1)
        self.assertEqual(status_timing.schema_check_count, 1)
        self.assertLessEqual(len(status_sql), 34)
        self.assertEqual(tuple(fixture.transport.calls), status_calls)
        print(
            "group-native-status", major, mode,
            status_timing.connection_count, status_timing.schema_check_count, len(status_sql),
        )
        if (major, mode) == ("20.0", "REMOTE"):
            with fixture.foundation.database.connect(
                fixture.foundation.database.registry_path
            ) as connection:
                connection.execute(
                    "UPDATE project_operation_intent SET result_json = ? WHERE operation_id = ?",
                    [canonical_json({**intent.result, "children_hash": content_hash("altered")}), intent.operation_id],
                )
            with self.assertRaises(MigrationOperationReplayError):
                dispatch.current_status(project_id, **args)
            with fixture.foundation.database.connect(
                fixture.foundation.database.registry_path
            ) as connection:
                connection.execute(
                    "UPDATE project_operation_intent SET result_json = ? WHERE operation_id = ?",
                    [canonical_json(intent.result), intent.operation_id],
                )
        with self.assertRaises(MigrationConflictError):
            dispatch.execute(
                *params, **confirmation, expected_approval_hash=approved.content_hash
            )
        self.assertEqual(writes, original_writes)
        restarted, reopened_journal = dispatcher(
            fixtures.compiled_group_runtime(fixture)
        )
        before_status = tuple(fixture.transport.calls)
        self.assertEqual(restarted.current_status(project_id, **args), status)
        self.assertEqual(tuple(fixture.transport.calls), before_status)
        with (
            collect_duckdb_request_timings() as timing,
            count_duckdb_statements() as statements,
        ):
            recovered = restarted.recover(
                *params, **args, expected_approval_hash=approved.content_hash
            )
        self.assertEqual(timing.lock_retry_count, 0)
        self.assertLessEqual(timing.connection_count, 23 if lost_reply else 41)
        self.assertLessEqual(timing.schema_check_count, 22 if lost_reply else 41)
        self.assertLessEqual(len(statements), 252 if lost_reply else 426)
        print(
            "group-native-recovery",
            major,
            mode,
            timing.connection_count,
            timing.schema_check_count,
            len(statements),
        )
        self.assertEqual(recovered.request, result.request)
        self.assertEqual(
            tuple(child.claim for child in recovered.children),
            tuple(child.claim for child in result.children),
        )
        self.assertTrue(
            all(
                child.verification.status.value == "VERIFIED"
                for child in recovered.children
            )
        )
        self.assertEqual(writes, original_writes)
        self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
        for child in recovered.children:
            self.assertEqual(reopened_journal.get_run(child.claim), child.run)
