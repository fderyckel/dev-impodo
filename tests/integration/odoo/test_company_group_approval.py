"""Exercise durable group preflight and explicit consent against actual owner stores."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.domain.odoo_database_binding import (
    OdooDatabaseGeneration,
    OdooDatabaseGenerationConflict,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
    utc_now,
)
from impodo.domain.run.models import MigrationRunState
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import (
    LOCAL_ACTOR,
    Actor,
    AuthorizationError,
    Capability,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.web.target_credentials import TargetCredentialRole, store_target_credential
from tests.integration.odoo import test_company_group_preflight as fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupApprovalTests(unittest.TestCase):
    def test_preflight_consent_and_exact_replay_both_majors_modes(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture, runtime, compiled, args = fixtures.compiled_group_fixture(
                    self, major, mode
                )
                service = runtime.approvals
                params = (fixture.inputs, fixture.mapping)
                previous_source = tuple(fixture.source_fake.calls)
                previous_destination = len(fixture.transport.calls)
                check_id = str(uuid4())
                denied = Actor(
                    LOCAL_ACTOR.identity, frozenset({Capability.PROJECT_VIEW})
                )
                status_args = {
                    "actor": args["actor"],
                    "group_id": args["group_id"],
                    "expected_draft_revision": args["expected_draft_revision"],
                }
                project_id = compiled.request.child_receipt.request.project_id
                status = service.current_review(project_id, **status_args)
                self.assertEqual(status.compilation, compiled)
                self.assertIsNone(status.preflight)
                self.assertIsNone(status.approval)
                self.assertFalse(status.can_approve)
                with self.assertRaises(MigrationConflictError):
                    service.current_review(
                        project_id,
                        **{**status_args, "expected_draft_revision": 2},
                    )
                with self.assertRaises(AuthorizationError):
                    service.current_review(project_id, **{**status_args, "actor": denied})
                with self.assertRaises(AuthorizationError):
                    service.check_and_record(
                        *params, **{**args, "actor": denied}, operation_id=check_id
                    )
                self.assertEqual(len(fixture.transport.calls), previous_destination)
                with (
                    collect_duckdb_request_timings() as timing,
                    count_duckdb_statements() as sql,
                ):
                    receipt = service.check_and_record(
                        *params, **args, operation_id=check_id
                    )
                self.assertTrue(receipt.report.no_drift, receipt.report.blockers)
                self.assertEqual(
                    receipt.request.compilation_hash, compiled.content_hash
                )
                self.assertEqual(receipt.request.sequence, 1)
                self.assertEqual(receipt.request.operation_id, check_id)
                self.assertEqual(
                    len(fixture.transport.calls) - previous_destination, 94
                )
                self.assertEqual(tuple(fixture.source_fake.calls), previous_source)
                self.assertEqual(timing.lock_retry_count, 0)
                self.assertLessEqual(timing.connection_count, 23)
                self.assertLessEqual(timing.schema_check_count, 23)
                execution_fences = sum(
                    "kind = 'COMPANY_GROUP_EXECUTION' LIMIT 1" in statement
                    for statement in sql
                )
                self.assertEqual(execution_fences, 1)
                # The native journal reservation fence adds one necessary
                # selective read; preserve the previous remaining SQL budget.
                self.assertLessEqual(len(sql) - execution_fences, 301)
                print(
                    "durable group preflight",
                    major,
                    mode,
                    timing.connection_count,
                    timing.schema_check_count,
                    len(sql),
                )
                intent = fixture.foundation.get_operation_intent(check_id)
                self.assertIs(
                    intent.kind, MigrationOperationKind.COMPANY_GROUP_PREFLIGHT
                )
                self.assertIs(intent.state, MigrationOperationState.COMMITTED)
                confirmation = {
                    **args,
                    "preflight_operation_id": check_id,
                    "expected_preflight_hash": receipt.content_hash,
                }
                checked_calls = tuple(fixture.transport.calls)
                status = service.current_review(project_id, **status_args)
                self.assertEqual(status.preflight, receipt)
                self.assertIs(status.preflight_status, MigrationOperationState.COMMITTED)
                self.assertTrue(status.can_approve)
                self.assertIsNone(status.approval)
                self.assertEqual(
                    service.check_and_record(*params, **args, operation_id=check_id),
                    receipt,
                )
                self.assertEqual(
                    service.reopen_preflight(*params, **confirmation), receipt
                )
                with self.assertRaises(MigrationNotFoundError):
                    service.reopen_approval(*params, **confirmation)
                with self.assertRaises(AuthorizationError):
                    service.approve(*params, **{**confirmation, "actor": denied})
                with self.assertRaises(MigrationOperationReplayError):
                    service.approve(
                        *params,
                        **{
                            **confirmation,
                            "expected_preflight_hash": content_hash("wrong preflight"),
                        },
                    )
                other = replace(
                    LOCAL_ACTOR,
                    identity=replace(LOCAL_ACTOR.identity, subject_id="other operator"),
                )
                with self.assertRaises(MigrationOperationReplayError):
                    service.approve(*params, **{**confirmation, "actor": other})
                with (
                    collect_duckdb_request_timings() as timing,
                    count_duckdb_statements() as sql,
                ):
                    approved = service.approve(*params, **confirmation)
                self.assertEqual(approved.preflight, receipt)
                self.assertIs(
                    approved.evidence.capability, Capability.EXPORT_PLAN_APPROVE
                )
                self.assertEqual(approved.evidence.approved_by, LOCAL_ACTOR.identity)
                self.assertEqual(approved.operation_id, receipt.approval_operation_id)
                self.assertEqual(timing.lock_retry_count, 0)
                self.assertLessEqual(timing.connection_count, 10)
                self.assertLessEqual(timing.schema_check_count, 10)
                self.assertLessEqual(len(sql), 132)
                print(
                    "group consent",
                    major,
                    mode,
                    timing.connection_count,
                    timing.schema_check_count,
                    len(sql),
                )
                self.assertEqual(service.approve(*params, **confirmation), approved)
                self.assertEqual(
                    service.reopen_approval(*params, **confirmation), approved
                )
                # A new runtime and the browser-facing current control read
                # require neither protected record pages nor Odoo calls.
                browser = fixtures.compiled_group_runtime(fixture).approvals
                with (
                    collect_duckdb_request_timings() as read_timing,
                    count_duckdb_statements() as read_sql,
                    patch.object(browser._compiled, "reopen", side_effect=AssertionError("protected plan scan")),
                ):
                    status = browser.current_review(project_id, **status_args)
                self.assertEqual(status.compilation, compiled)
                self.assertEqual(status.preflight, receipt)
                self.assertEqual(status.approval, approved)
                self.assertTrue(status.can_approve)
                self.assertEqual(read_timing.lock_retry_count, 0)
                self.assertEqual(read_timing.connection_count, 1)
                self.assertEqual(read_timing.schema_check_count, 1)
                self.assertLessEqual(len(read_sql), 32)
                print("group current review", major, mode,
                      read_timing.connection_count, read_timing.schema_check_count, len(read_sql))
                preflight_only = Actor(
                    LOCAL_ACTOR.identity,
                    frozenset({Capability.PROJECT_VIEW, Capability.PREFLIGHT_RUN, Capability.PROTECTED_EVIDENCE_READ}),
                )
                status = browser.current_review(
                    project_id, **{**status_args, "actor": preflight_only}
                )
                self.assertEqual(status.preflight, receipt)
                self.assertIsNone(status.approval)
                self.assertFalse(status.can_approve)
                approval_intent = fixture.foundation.get_operation_intent(
                    approved.operation_id
                )
                self.assertIs(
                    approval_intent.kind, MigrationOperationKind.COMPANY_GROUP_APPROVE
                )
                self.assertIs(approval_intent.state, MigrationOperationState.COMMITTED)
                self.assertEqual(tuple(fixture.transport.calls), checked_calls)
                self.assertEqual(tuple(fixture.source_fake.calls), previous_source)
                for child in compiled.request.child_receipt.children:
                    run = fixture.foundation.get_migration_run(child.migration_run_id)
                    self.assertIs(run.state, MigrationRunState.DRAFT)
                    self.assertIsNone(run.target_binding_id)

                # Exercise each rejection against the same actual persisted owners.
                if (major, mode) == ("19.0", "LOCAL"):
                    with patch.object(
                        service._repository, "_clock", return_value=receipt.expires_at
                    ):
                        expired = service.current_review(project_id, **status_args)
                        self.assertEqual(expired.preflight, receipt)
                        self.assertFalse(expired.can_approve)
                        self.assertIsNone(expired.approval)
                        self.assertEqual(
                            service.check_and_record(
                                *params, **args, operation_id=check_id
                            ),
                            receipt,
                        )
                        with self.assertRaisesRegex(
                            MigrationConflictError, "check again"
                        ):
                            service.approve(*params, **confirmation)
                        with self.assertRaises(MigrationConflictError):
                            service.reopen_approval(*params, **confirmation)
                    self.assertEqual(tuple(fixture.transport.calls), checked_calls)
                elif (major, mode) == ("19.0", "REMOTE"):
                    state = fixture.admission_service.admit(
                        *params, actor=LOCAL_ACTOR
                    ).workspace
                    store_target_credential(
                        fixture.secret_store,
                        state,
                        TargetCredentialRole.DESTINATION_TRANSFER,
                        "fictional replacement key",
                        persistent=False,
                    )
                    with self.assertRaises(WorkspaceError):
                        service.reopen_approval(*params, **confirmation)
                    self.assertEqual(tuple(fixture.transport.calls), checked_calls)
                elif (major, mode) == ("20.0", "LOCAL"):
                    # A newer interrupted check invalidates prior consent at reservation,
                    # before any additional remote reads. New explicit check can recover.
                    interrupted_id = str(uuid4())

                    def interrupted(
                        *_,
                        _service=service,
                        _params=params,
                        _confirmation=confirmation,
                        _project_id=project_id,
                        _status_args=status_args,
                        **__,
                    ):
                        with self.assertRaises(MigrationConflictError):
                            _service.reopen_approval(*_params, **_confirmation)
                        pending = _service.current_review(_project_id, **_status_args)
                        self.assertIs(pending.preflight_status, MigrationOperationState.PENDING)
                        self.assertIsNone(pending.preflight)
                        self.assertIsNone(pending.approval)
                        self.assertFalse(pending.can_approve)
                        raise RuntimeError("fictional check interruption")

                    with (
                        patch.object(
                            runtime.preflight, "check", side_effect=interrupted
                        ),
                        self.assertRaisesRegex(RuntimeError, "check interruption"),
                    ):
                        service.check_and_record(
                            *params, **args, operation_id=interrupted_id
                        )
                    self.assertEqual(tuple(fixture.transport.calls), checked_calls)
                    self.assertIs(
                        fixture.foundation.get_operation_intent(interrupted_id).state,
                        MigrationOperationState.FAILED,
                    )
                    failed = service.current_review(project_id, **status_args)
                    self.assertIs(failed.preflight_status, MigrationOperationState.FAILED)
                    self.assertIsNone(failed.preflight)
                    self.assertIsNone(failed.approval)
                    self.assertFalse(failed.can_approve)
                    with self.assertRaises(MigrationConflictError):
                        service.reopen_approval(*params, **confirmation)
                    fixture.transport.rows[4][fixture.source_fake.model][0][
                        "x_setting"
                    ] = "Changed after review"
                    drift_id = str(uuid4())
                    drift = service.check_and_record(
                        *params, **args, operation_id=drift_id
                    )
                    self.assertEqual(drift.request.sequence, 3)
                    self.assertFalse(drift.report.no_drift)
                    with self.assertRaises(MigrationConflictError):
                        service.approve(
                            *params,
                            **args,
                            preflight_operation_id=drift_id,
                            expected_preflight_hash=drift.content_hash,
                        )
                    with self.assertRaises(MigrationConflictError):
                        service.reopen_approval(*params, **confirmation)
                else:
                    binding = fixture.destination_binding
                    fixture.ledger.declare(
                        OdooDatabaseGeneration(
                            binding.organization_id,
                            binding.scope_hash,
                            1,
                            previous_generation_hash=binding.generation_hash,
                            operation_id=str(uuid4()),
                            actor=LOCAL_ACTOR.identity,
                            declared_at=utc_now(),
                            reason="Fictional test reset",
                        ),
                        expected_generation_hash=binding.generation_hash,
                    )
                    with self.assertRaises(
                        (MigrationConflictError, OdooDatabaseGenerationConflict)
                    ):
                        service.reopen_approval(*params, **confirmation)
                    with self.assertRaises(
                        (MigrationConflictError, OdooDatabaseGenerationConflict)
                    ):
                        service.current_review(project_id, **status_args)
                    self.assertEqual(tuple(fixture.transport.calls), checked_calls)

    def test_uncompiled_create_cannot_acquire_group_consent(self):
        fixture, runtime, compiled, args = fixtures.compiled_group_fixture(
            self, "20.0", "REMOTE", missing=True
        )
        params = (fixture.inputs, fixture.mapping)
        before = tuple(fixture.transport.calls)
        check_id = str(uuid4())
        receipt = runtime.approvals.check_and_record(
            *params, **args, operation_id=check_id
        )
        self.assertEqual(receipt.request.compilation_hash, compiled.content_hash)
        self.assertIn("GROUP_COMPILED_ROWS_UNQUALIFIED", receipt.report.blockers)
        self.assertFalse(receipt.report.no_drift)
        status = runtime.approvals.current_review(
            receipt.request.owner.project_id, **args
        )
        self.assertEqual(status.preflight, receipt)
        self.assertFalse(status.can_approve)
        self.assertIsNone(status.approval)
        with self.assertRaises(MigrationConflictError):
            runtime.approvals.approve(
                *params,
                **args,
                preflight_operation_id=check_id,
                expected_preflight_hash=receipt.content_hash,
            )
        self.assertEqual(tuple(fixture.transport.calls), before)
        with self.assertRaises(MigrationNotFoundError):
            fixture.foundation.get_operation_intent(receipt.approval_operation_id)

    def test_lost_reply_reopen_tampering_and_new_revision_fence(self):
        fixture, runtime, compiled, args = fixtures.compiled_group_fixture(
            self, "20.0", "LOCAL"
        )
        params = (fixture.inputs, fixture.mapping)
        before_source = tuple(fixture.source_fake.calls)
        before_destination = len(fixture.transport.calls)
        operation_id = str(uuid4())
        service = runtime.approvals
        real_commit = service._repository.commit

        def commit_then_lose(*args, **kwargs):
            real_commit(*args, **kwargs)
            raise RuntimeError("fictional lost preflight commit reply")

        with (
            patch.object(service._repository, "commit", side_effect=commit_then_lose),
            self.assertRaisesRegex(RuntimeError, "lost preflight"),
        ):
            service.check_and_record(*params, **args, operation_id=operation_id)
        self.assertEqual(len(fixture.transport.calls) - before_destination, 94)
        checked_calls = tuple(fixture.transport.calls)
        self.assertIs(
            fixture.foundation.get_operation_intent(operation_id).state,
            MigrationOperationState.COMMITTED,
        )
        # A new runtime has no in-memory check or approval candidate.
        runtime = fixtures.compiled_group_runtime(fixture)
        service = runtime.approvals
        receipt = service.check_and_record(*params, **args, operation_id=operation_id)
        self.assertEqual(receipt.request.compilation_hash, compiled.content_hash)
        confirmation = {
            **args,
            "preflight_operation_id": operation_id,
            "expected_preflight_hash": receipt.content_hash,
        }
        real_approval = service._repository.approval

        def approval_then_lose(*args, **kwargs):
            real_approval(*args, **kwargs)
            raise RuntimeError("fictional lost approval commit reply")

        with (
            patch.object(
                service._repository, "approval", side_effect=approval_then_lose
            ),
            self.assertRaisesRegex(RuntimeError, "lost approval"),
        ):
            service.approve(*params, **confirmation)
        runtime = fixtures.compiled_group_runtime(fixture)
        service = runtime.approvals
        consent = service.reopen_approval(*params, **confirmation)
        self.assertEqual(service.approve(*params, **confirmation), consent)
        self.assertEqual(tuple(fixture.transport.calls), checked_calls)
        self.assertEqual(tuple(fixture.source_fake.calls), before_source)

        intent = fixture.foundation.get_operation_intent(consent.operation_id)
        with fixture.foundation.database.connect(
            fixture.foundation.database.registry_path
        ) as connection:
            connection.execute(
                "UPDATE project_operation_intent SET result_json = ? WHERE operation_id = ?",
                [
                    canonical_json(
                        {**intent.result, "receipt_hash": content_hash("altered")}
                    ),
                    consent.operation_id,
                ],
            )
        with self.assertRaises(MigrationOperationReplayError):
            service.reopen_approval(*params, **confirmation)
        with self.assertRaises(MigrationOperationReplayError):
            service.current_review(consent.preflight.request.owner.project_id, **args)
        with fixture.foundation.database.connect(
            fixture.foundation.database.registry_path
        ) as connection:
            connection.execute(
                "UPDATE project_operation_intent SET result_json = ? WHERE operation_id = ?",
                [canonical_json(intent.result), consent.operation_id],
            )
        self.assertEqual(service.reopen_approval(*params, **confirmation), consent)
        self.assertEqual(tuple(fixture.transport.calls), checked_calls)

        checked = runtime.matching.check(
            actor=LOCAL_ACTOR,
            inputs=fixture.inputs,
            mapping=fixture.mapping,
            choices=fixture.choices,
        )
        next_draft = runtime.drafts.save_checked(
            *params,
            checked,
            actor=LOCAL_ACTOR,
            group_id=args["group_id"],
            operation_id=str(uuid4()),
            expected_revision=args["expected_draft_revision"],
        )
        self.assertEqual(next_draft.revision.revision, 2)
        revised_calls = tuple(fixture.transport.calls)
        with self.assertRaises(MigrationConflictError):
            service.reopen_approval(*params, **confirmation)
        with self.assertRaises(MigrationConflictError):
            service.current_review(consent.preflight.request.owner.project_id, **args)
        status = service.current_review(
            consent.preflight.request.owner.project_id,
            **{**args, "expected_draft_revision": 2},
        )
        self.assertIsNone(status.compilation)
        self.assertIsNone(status.preflight)
        self.assertIsNone(status.approval)
        self.assertFalse(status.can_approve)
        self.assertEqual(tuple(fixture.transport.calls), revised_calls)
        self.assertEqual(tuple(fixture.source_fake.calls), before_source)
