"""Exercise durable protected, DRAFT-only group ownership in actual local stores."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.company_transfer_group_repository import (
    DuckDbCompanyTransferGroupRepository,
)
from impodo.adapters.duckdb.migration_foundation_repository import (
    MigrationFoundationRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.adapters.protected_project_evidence_store import (
    ProtectedProjectEvidenceStore,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewChoice,
)
from impodo.domain.odoo.company_group_review_decisions import CompanyReviewKeepChoices
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
    MigrationOperationReplayError,
)
from impodo.domain.shared.access import (
    LOCAL_ACTOR,
    Actor,
    AuthorizationError,
    Capability,
)
from impodo.domain.workspace.workbench import WorkspaceStateError
from impodo.web.composition.company_group_matching import (
    build_company_group_draft_service,
    build_company_group_matching_service,
)
from impodo.web.target_credentials import TargetCredentialRole, store_target_credential
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupDraftServiceTests(unittest.TestCase):
    @staticmethod
    def _check(fixture):
        return build_company_group_matching_service(
            access=fixture.access,
            bindings=fixture.bindings,
            destination_workspaces=fixture.state_reader,
            secret_store=fixture.secret_store,
            projection=fixture.projection,
            gateway_factory=lambda state, secret, cancellation: (
                Json2CompanyDestinationMatchingGateway(
                    state,
                    secret,
                    transport=fixture.transport,
                    cancellation=cancellation,
                )
            ),
        ).check(
            actor=LOCAL_ACTOR,
            inputs=fixture.inputs,
            mapping=fixture.mapping,
            choices=fixture.choices,
        )

    @staticmethod
    def _service(fixture, *, foundation=None, evidence=None):
        return build_company_group_draft_service(
            access=fixture.access,
            bindings=fixture.bindings,
            destination_workspaces=fixture.state_reader,
            secret_store=fixture.secret_store,
            foundation=foundation or fixture.foundation,
            project_evidence=evidence or fixture.project_evidence,
        )

    @staticmethod
    def _save(
        service,
        fixture,
        checked,
        group_id,
        operation_id,
        revision=None,
        keeps=(),
        actor=LOCAL_ACTOR,
    ):
        return service.save_checked(
            fixture.inputs,
            fixture.mapping,
            checked,
            actor=actor,
            group_id=group_id,
            operation_id=operation_id,
            expected_revision=revision,
            keep_choices=keeps,
        )

    def test_save_reopen_exact_history_and_replay_both_majors_modes(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fixture = fixtures.company_destination_fixture(
                    self,
                    version,
                    mode,
                    compare_extra=True,
                    compare_membership=True,
                )
                checked = self._check(fixture)
                owner = fixture.inputs.projection.receipt.acceptance
                project_id = owner.project_id
                group_id, op1, op2 = str(uuid4()), str(uuid4()), str(uuid4())
                runs = tuple(fixture.foundation.list_migration_runs(project_id))
                workspaces = tuple(
                    fixture.foundation.list_project_migration_workspaces(project_id)
                )
                remote = tuple(fixture.transport.calls)
                source_calls = tuple(fixture.source_fake.calls)
                service = self._service(fixture)
                put = fixture.project_evidence.put_artifact

                def assert_no_owner(*args, put=put, **kwargs):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    return put(*args, **kwargs)

                with (
                    patch.object(
                        fixture.project_evidence,
                        "put_artifact",
                        side_effect=assert_no_owner,
                    ),
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    first = self._save(service, fixture, checked, group_id, op1)
                self.assertLessEqual(timings.connection_count, 12)
                self.assertLessEqual(timings.schema_check_count, 12)
                self.assertLessEqual(len(sql), 160)
                self.assertEqual(timings.lock_retry_count, 0)
                self.assertEqual(first.revision.revision, 1)
                self.assertEqual(
                    first.revision.request.review_hash, checked.review.content_hash
                )
                self.assertEqual(first.revision.request.totals.blocked, 1)
                self.assertEqual(
                    first.revision.request.ownership_hash,
                    checked.ownership.content_hash,
                )
                self.assertEqual(first.revision.to_dict()["state"], "DRAFT")
                self.assertEqual(first.manifest.row_count, 1)
                ((dataset_id, (decision,)),) = checked.review.models
                (factor,) = [
                    effect
                    for effect in decision.effects
                    if effect.comparison.effect.field_name == "factor"
                ]
                keep = CompanyGroupReviewChoice(
                    dataset_id,
                    1,
                    CompanyReviewKeepChoices(
                        decision.comparison_hash,
                        (factor.effect_key,),
                        True,
                    ),
                )
                second = self._save(
                    service, fixture, checked, group_id, op2, 1, (keep,)
                )
                self.assertEqual(second.revision.revision, 2)
                self.assertEqual(second.revision.request.totals.blocked, 0)
                self.assertNotEqual(
                    second.revision.request.review_hash,
                    first.revision.request.review_hash,
                )
                # New repository and evidence owners reopen actual persisted
                # bytes, without any retained database connection. The shared
                # capture fixture also owns extra trial paths; do not rerun the
                # production root-layout admission against that fixture root.
                reopened_foundation = MigrationFoundationRepository(
                    fixture.foundation.database
                )
                reopened_evidence = ProtectedProjectEvidenceStore(
                    fixture.foundation.database.root,
                    fixture.secret_store,
                )
                reopened = self._service(
                    fixture, foundation=reopened_foundation, evidence=reopened_evidence
                )
                self.assertEqual(
                    reopened.load(project_id, group_id, actor=LOCAL_ACTOR).revision,
                    second.revision,
                )
                self.assertEqual(
                    reopened.load(
                        project_id, group_id, actor=LOCAL_ACTOR, revision=1
                    ).revision,
                    first.revision,
                )
                self.assertEqual(
                    self._save(reopened, fixture, checked, group_id, op1).revision,
                    first.revision,
                )
                (row,) = reopened.read_page(
                    project_id, group_id, 1, actor=LOCAL_ACTOR, revision=2
                )
                self.assertEqual(row["dataset_id"], dataset_id)
                self.assertEqual(row["identity"]["destination_record_id"], 501)
                self.assertEqual(
                    row["impact"]["direct"]["observed_outside_company_ids"], [12]
                )
                self.assertEqual(
                    row["decision"]["keep"]["keep_effect_keys"], [factor.effect_key]
                )
                self.assertTrue(row["decision"]["keep"]["keep_membership"])
                self.assertEqual(tuple(fixture.transport.calls), remote)
                self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
                self.assertEqual(
                    tuple(reopened_foundation.list_migration_runs(project_id)), runs
                )
                self.assertEqual(
                    tuple(
                        reopened_foundation.list_project_migration_workspaces(
                            project_id
                        )
                    ),
                    workspaces,
                )
                with reopened_foundation.database.connect(
                    reopened_foundation.registry_path
                ) as connection:
                    stored = connection.execute(
                        "SELECT revision_json FROM company_transfer_group_revision ORDER BY revision"
                    ).fetchall()
                    self.assertEqual(len(stored), 2)
                    for (entry,) in stored:
                        payload = json.loads(entry)
                        self.assertNotIn("mapping_pairs", payload)
                        self.assertNotIn('"company_ids"', entry)
                        self.assertNotIn('"target_id"', entry)
                        self.assertNotIn("North setting", entry)
                    self.assertEqual(
                        connection.execute(
                            "SELECT count(*) FROM project_operation_intent WHERE kind = 'COMPANY_GROUP_DRAFT_SAVE' AND state = 'COMMITTED'"
                        ).fetchone(),
                        (2,),
                    )
                with self.assertRaisesRegex(WorkspaceStateError, "multi-company"):
                    fixture.state_reader.get(fixture.workspace.workspace_id)

    def test_drift_wrong_owner_replay_and_unauthorized_requests_leave_previous_draft(
        self,
    ):
        fixture = fixtures.company_destination_fixture(
            self, "20.0", "REMOTE", compare_extra=True
        )
        checked = self._check(fixture)
        service = self._service(fixture)
        owner = fixture.inputs.projection.receipt.acceptance
        group_id, operation_id = str(uuid4()), str(uuid4())
        first = self._save(service, fixture, checked, group_id, operation_id)
        denied = Actor(LOCAL_ACTOR.identity, frozenset({Capability.PROJECT_VIEW}))
        with self.assertRaises(AuthorizationError):
            self._save(
                service, fixture, checked, group_id, str(uuid4()), 1, actor=denied
            )
        with self.assertRaises(AuthorizationError):
            service.load(owner.project_id, group_id, actor=denied)
        with self.assertRaises(MigrationNotFoundError):
            service.load(str(uuid4()), group_id, actor=LOCAL_ACTOR)
        with self.assertRaises(MigrationConflictError):
            self._save(service, fixture, checked, group_id, str(uuid4()))
        with self.assertRaises(MigrationOperationReplayError):
            self._save(service, fixture, checked, str(uuid4()), operation_id)
        altered = replace(checked, order=replace(checked.order, contexts=()))
        with self.assertRaisesRegex(MigrationConflictError, "dependency order changed"):
            self._save(service, fixture, altered, group_id, str(uuid4()), 1)

        put = fixture.project_evidence.put_artifact
        rotated = False

        def rotate_after_stage(*args, **kwargs):
            nonlocal rotated
            result = put(*args, **kwargs)
            if not rotated:
                rotated = True
                self.assertIsNone(getattr(_read_databases, "connections", None))
                store_target_credential(
                    fixture.secret_store,
                    fixture.workspace,
                    TargetCredentialRole.DESTINATION_TRANSFER,
                    "replacement",
                    persistent=False,
                )
            return result

        pending = str(uuid4())
        with (
            patch.object(
                fixture.project_evidence, "put_artifact", side_effect=rotate_after_stage
            ),
            self.assertRaisesRegex(
                (WorkspaceStateError, ValueError), "destination transfer key"
            ),
        ):
            self._save(service, fixture, checked, group_id, pending, 1)
        self.assertEqual(
            service.load(owner.project_id, group_id, actor=LOCAL_ACTOR).revision,
            first.revision,
        )
        self.assertEqual(
            DuckDbCompanyTransferGroupRepository(fixture.foundation).get(
                owner.project_id, group_id
            ),
            first.revision,
        )
        with fixture.foundation.database.connect(
            fixture.foundation.registry_path
        ) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM company_transfer_group_revision"
                ).fetchone(),
                (1,),
            )
            self.assertEqual(
                connection.execute(
                    "SELECT state FROM project_operation_intent WHERE operation_id = ?",
                    [pending],
                ).fetchone(),
                ("PENDING",),
            )


if __name__ == "__main__":
    unittest.main()
