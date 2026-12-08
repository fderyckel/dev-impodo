"""Provision exact company child DRAFTs in real local registry and store owners."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.company_group_child_repository import (
    DuckDbCompanyGroupChildRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingSourceService,
)
from impodo.application.data_version.company_group_execution_source import (
    prepare_company_group_execution_source,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
    MigrationOperationReplayError,
    MigrationOperationState,
)
from impodo.domain.run.models import MigrationRunPurpose, MigrationRunState
from impodo.domain.run.setup import MigrationRunTargetSetup, OdooConnectionMode
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.workspace.models import MigrationWorkspaceSetupState
from impodo.web.composition.company_group_matching import (
    build_company_group_child_service,
)
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.integration.odoo import test_company_group_draft_service as draft_tests
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupChildServiceTests(unittest.TestCase):
    def _prepare(self, version, mode):
        fixture = fixtures.company_destination_fixture(
            self, version, mode, compare_extra=True, compare_membership=True
        )
        checked = draft_tests.CompanyGroupDraftServiceTests._check(fixture)
        group_id = str(uuid4())
        drafts = draft_tests.CompanyGroupDraftServiceTests._service(fixture)
        draft = draft_tests.CompanyGroupDraftServiceTests._save(
            drafts, fixture, checked, group_id, str(uuid4())
        )
        return fixture, checked, drafts, draft

    @staticmethod
    def _service(fixture):
        return build_company_group_child_service(
            access=fixture.access,
            bindings=fixture.bindings,
            destination_workspaces=fixture.state_reader,
            secret_store=fixture.secret_store,
            foundation=fixture.foundation,
            project_evidence=fixture.project_evidence,
        )

    def _provision(self, service, fixture, checked, draft, operation_id, *, fault=None):
        return service.provision_checked(
            fixture.inputs,
            fixture.mapping,
            checked,
            actor=LOCAL_ACTOR,
            group_id=draft.revision.request.owner.group_id,
            expected_draft_revision=draft.revision.revision,
            operation_id=operation_id,
            purpose=MigrationRunPurpose.TEST,
            fault=fault,
        )

    def _assert_ordinary_blocked(self, foundation, run, workspace):
        with self.assertRaisesRegex(MigrationConflictError, "company group child"):
            foundation.migration_run_is_mutable(run.migration_run_id)
        with self.assertRaisesRegex(MigrationConflictError, "company group child"):
            foundation.replace_migration_run_target_setup(
                MigrationRunTargetSetup(
                    run.migration_run_id,
                    run.project_id,
                    1,
                    OdooConnectionMode.REMOTE,
                    "https://example.invalid",
                    "test",
                    ("account",),
                    run.updated_at,
                ),
                expected_revision=None,
                actor=LOCAL_ACTOR,
            )
        with self.assertRaisesRegex(MigrationConflictError, "company group child"):
            foundation.save_migration_run(
                replace(run, label="ordinary edit"),
                expected_revision=run.optimistic_revision,
                event_type="MIGRATION_RUN_EDITED",
                actor=LOCAL_ACTOR,
            )
        with self.assertRaisesRegex(MigrationConflictError, "company group child"):
            foundation.save_migration_workspace(
                replace(workspace, display_name="ordinary edit"),
                expected_revision=workspace.optimistic_revision,
                event_type="MIGRATION_WORKSPACE_EDITED",
                actor=LOCAL_ACTOR,
            )
        with self.assertRaises(MigrationNotFoundError):
            foundation.resolve_workspace_access_context(workspace.workspace_id)

    def test_provision_draft_foundations_and_replay_both_majors_modes(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fixture, checked, _, draft = self._prepare(version, mode)
                service = self._service(fixture)
                foundation = fixture.foundation
                owner = draft.revision.request.owner
                remote = tuple(fixture.transport.calls)
                source = tuple(fixture.source_fake.calls)
                operation_id = str(uuid4())
                create = foundation.database.create_workspace_store

                def without_owner(workspace, create=create):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    return create(workspace)

                with (
                    patch.object(
                        foundation.database,
                        "create_workspace_store",
                        side_effect=without_owner,
                    ),
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    receipt = self._provision(
                        service, fixture, checked, draft, operation_id
                    )
                self.assertLessEqual(timings.connection_count, 12)
                self.assertLessEqual(timings.schema_check_count, 9)
                self.assertLessEqual(len(sql), 162)
                self.assertEqual(timings.lock_retry_count, 0)

                self.assertEqual(len(receipt.children), len(fixture.mapping.contexts))
                self.assertEqual(
                    receipt.request.draft_hash, draft.revision.content_hash
                )
                self.assertEqual(
                    tuple(
                        child.projection.source_context_hash
                        for child in receipt.children
                    ),
                    tuple(
                        context.source.context_hash
                        for context in fixture.mapping.contexts
                    ),
                )
                for child, mapped in zip(
                    receipt.children, fixture.mapping.contexts, strict=True
                ):
                    projection = child.projection
                    source_view = fixture.inputs.context_for(
                        projection.source_context_hash
                    )
                    self.assertEqual(
                        projection.destination_context_hash,
                        mapped.destination_context_hash,
                    )
                    self.assertEqual(
                        projection.source_selection_hash,
                        source_view.selection.content_hash,
                    )
                    self.assertEqual(
                        projection.source_schema_hash, source_view.schema.content_hash
                    )
                    self.assertEqual(
                        projection.relationship_scope_hash,
                        source_view.relationship_scope.content_hash,
                    )
                    run = foundation.get_migration_run(child.migration_run_id)
                    workspace = foundation.get_migration_workspace(child.workspace_id)
                    self.assertEqual(run.state, MigrationRunState.DRAFT)
                    self.assertEqual(run.run_number, child.run_number)
                    self.assertEqual(run.data_version_id, owner.data_version_id)
                    self.assertIsNone(run.target_binding_id)
                    self.assertIsNone(
                        foundation.get_migration_run_target_setup(run.migration_run_id)
                    )
                    self.assertEqual(
                        workspace.setup_state, MigrationWorkspaceSetupState.DRAFT
                    )
                    self.assertIsNone(workspace.recipe_application_id)
                    self.assertTrue(
                        foundation.database.workspace_store_path(
                            owner.project_id, workspace.workspace_id
                        ).is_file()
                    )
                    self.assertFalse(
                        (
                            foundation.database.workspace_directory(
                                owner.project_id, workspace.workspace_id
                            )
                            / "workspace-engine.duckdb"
                        ).is_file()
                    )
                    self._assert_ordinary_blocked(foundation, run, workspace)
                self.assertEqual(tuple(fixture.transport.calls), remote)
                self.assertEqual(tuple(fixture.source_fake.calls), source)
                # New service instance reopens exact persisted identity and verifies each store.
                self.assertEqual(
                    self._provision(
                        self._service(fixture), fixture, checked, draft, operation_id
                    ),
                    receipt,
                )
                with self.assertRaises(MigrationOperationReplayError):
                    self._provision(service, fixture, checked, draft, str(uuid4()))

    def test_interrupted_store_link_is_pending_and_resumes_without_duplicate_roots(
        self,
    ):
        fixture, checked, _, draft = self._prepare("20.0", "REMOTE")
        service = self._service(fixture)
        foundation = fixture.foundation
        owner = draft.revision.request.owner
        operation_id = str(uuid4())

        def fault(stage):
            if stage == "GROUP_CHILD_STORE_LINKED":
                raise RuntimeError("simulated interruption after linking one store")

        with self.assertRaisesRegex(RuntimeError, "simulated interruption"):
            self._provision(service, fixture, checked, draft, operation_id, fault=fault)
        intent = foundation.get_operation_intent(operation_id)
        self.assertEqual(intent.state, MigrationOperationState.PENDING)
        self.assertEqual(intent.stage, "GROUP_CHILD_ROOTS_RESERVED")
        with foundation.database.connect(foundation.registry_path) as conn:
            rows = conn.execute(
                "SELECT migration_run_id, workspace_id FROM company_group_child_context WHERE group_id = ? ORDER BY source_context_hash",
                [owner.group_id],
            ).fetchall()
        self.assertEqual(len(rows), len(fixture.mapping.contexts))
        for run_id, workspace_id in rows:
            run = foundation.get_migration_run(run_id)
            workspace = foundation._get_workspace_registry(workspace_id)
            self._assert_ordinary_blocked(foundation, run, workspace)
        # Recover using only a fresh protected source reconstruction and the
        # authenticated draft, without the original in-memory match result.
        expanded = prepare_company_group_execution_source(
            CompanyContextMatchingSourceService(fixture.projection),
            fixture.inputs,
            actor=LOCAL_ACTOR,
        )
        receipt = self._service(fixture).resume_from_draft(
            expanded,
            fixture.mapping,
            actor=LOCAL_ACTOR,
            group_id=owner.group_id,
            expected_draft_revision=1,
            operation_id=operation_id,
        )
        for child in receipt.children:
            full = expanded.context_for(child.projection.source_context_hash)
            self.assertEqual(
                full.selection.content_hash, child.projection.source_selection_hash
            )
            self.assertEqual(
                full.schema.content_hash, child.projection.source_schema_hash
            )
        self.assertEqual(
            set(rows),
            {
                (child.migration_run_id, child.workspace_id)
                for child in receipt.children
            },
        )
        self.assertEqual(
            foundation.get_operation_intent(operation_id).state,
            MigrationOperationState.COMMITTED,
        )

    def test_new_revision_cannot_publish_stale_pending_child_roots(self):
        fixture, checked, drafts, draft = self._prepare("19.0", "LOCAL")
        service = self._service(fixture)
        owner = draft.revision.request.owner
        operation_id = str(uuid4())

        def fault(stage):
            if stage == "GROUP_CHILD_ROOTS_RESERVED":
                raise RuntimeError("simulated interruption before store links")

        with self.assertRaises(RuntimeError):
            self._provision(service, fixture, checked, draft, operation_id, fault=fault)
        repository = DuckDbCompanyGroupChildRepository(fixture.foundation)
        request = repository.existing_request(
            draft.revision, operation_id, actor=LOCAL_ACTOR
        )
        with self.assertRaisesRegex(
            MigrationConflictError, "Link every company child foundation store"
        ):
            repository.commit(draft.revision, request, actor=LOCAL_ACTOR)
        revised = draft_tests.CompanyGroupDraftServiceTests._save(
            drafts,
            fixture,
            checked,
            owner.group_id,
            str(uuid4()),
            revision=1,
        )
        with self.assertRaisesRegex(MigrationConflictError, "current reviewed DRAFT"):
            self._provision(service, fixture, checked, draft, operation_id)
        fresh = self._provision(service, fixture, checked, revised, str(uuid4()))
        self.assertEqual(fresh.request.draft_revision, 2)
        self.assertEqual(
            fixture.foundation.get_operation_intent(operation_id).state,
            MigrationOperationState.PENDING,
        )


if __name__ == "__main__":
    unittest.main()
