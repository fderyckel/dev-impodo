"""Verify accepted group evidence cannot become an ordinary run or projection."""

from __future__ import annotations

import unittest
from itertools import product
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from impodo.adapters.duckdb.derived_entity_repository import DerivedEntityRepository
from impodo.adapters.duckdb.migration_run_planning_repository import (
    MigrationRunPlanningRepository,
)
from impodo.adapters.duckdb.migration_workspace_engine_database import (
    FixedMigrationWorkspaceEngineDatabase,
    MigrationWorkspaceEngineDatabase,
)
from impodo.adapters.duckdb.migration_workspace_state_repository import (
    MigrationWorkspaceStateRepository,
)
from impodo.adapters.duckdb.odoo_saved_data_archive import OdooSavedDataArchiveBackend
from impodo.adapters.duckdb.projected_preparation_source_repository import (
    ProjectedPreparationSourceRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_acceptance_receipt import (
    MULTI_COMPANY_ACCEPTED_SOURCE_MESSAGE,
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.application.data_version.service import DataVersionService
from impodo.application.data_version.source_packages import (
    SourcePackageState,
    WorkspaceSourceProjectionService,
)
from impodo.application.odoo_saved_data_workspaces import OdooSavedDataWorkspaceService
from impodo.application.project.service import MigrationProjectService
from impodo.application.run.application_materialization import (
    RunApplicationMaterializer,
)
from impodo.application.run.planning_service import MigrationRunPlanningService
from impodo.application.run.service import MigrationRunService
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.application.workspace.preparation.job_models import PreparationWorkspace
from impodo.application.workspace.service import MigrationWorkspaceService
from impodo.domain.data_version.models import DataVersionState
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    MigrationNotFoundError,
    MigrationOperationState,
    utc_now,
)
from impodo.domain.run.contracts import MigrationRunPlanningError
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from impodo.domain.workspace.workbench import WorkspaceStateError, WorkspaceStateService
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_scoped_capture as capture_fixture
from tests.support.database_probe import count_duckdb_statements


class SimulatedInterruption(RuntimeError):
    pass


def interrupt_after_store_freeze(stage: str) -> None:
    if stage == "STORE_CREATED":
        raise SimulatedInterruption("Interrupted after the source-store freeze")


def interrupt_after_reservation(stage: str) -> None:
    if stage == "INTENT_RESERVED":
        raise SimulatedInterruption("Interrupted before ordinary root creation")


class CompanyAcceptanceProjectionGuardTests(unittest.TestCase):
    def test_frozen_group_blocks_ordinary_paths_before_intents_and_after_reopen(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                pending = []

                def reserve_before_selection(repository, owner):
                    pending.extend(self._reserve_ordinary_intents(repository, owner))

                fake, scopes, captures, binding, repository, draft = (
                    capture_fixture.CompanyScopedCaptureTests.fixture(
                        self,
                        version=version,
                        mode=mode,
                        before_scope_save=reserve_before_selection,
                    )
                )
                authorization = CapabilityAuthorizationPolicy()
                projects = MigrationProjectService(repository, authorization)
                data_versions = DataVersionService(repository, authorization)
                runs = MigrationRunService(repository, authorization)
                workspaces = MigrationWorkspaceService(repository, authorization)
                projections = WorkspaceSourceProjectionService(
                    repository, authorization
                )
                access = WorkspaceAccessService(repository, authorization)
                engine = MigrationWorkspaceEngineDatabase(repository.database)
                state_repository = MigrationWorkspaceStateRepository(engine, repository)
                workspace_states = WorkspaceStateService(state_repository, access)
                owner = repository.get_migration_workspace(binding.workspace_id)
                # Selecting a group does not break its existing draft capture owner.
                workspace_states.provision_migration_workspace(
                    owner.workspace_id,
                    actor=LOCAL_ACTOR,
                    name="Fictional accounts",
                    source_system="Fictional Odoo",
                    source_mode="ODOO",
                    data_classification="INTERNAL",
                    retention_days=365,
                )
                self.assertEqual(
                    state_repository.get(owner.workspace_id).workspace_id,
                    owner.workspace_id,
                )
                self._assert_new_intents_blocked(
                    repository, runs, workspaces, owner, "fresh multi-company capture"
                )
                for operation_id, resume in pending:
                    intent = repository.get_operation_intent(operation_id)
                    self.assertIs(intent.state, MigrationOperationState.PENDING)
                    with self.assertRaisesRegex(
                        MigrationFoundationError, "fresh multi-company capture"
                    ):
                        resume(operation_id, actor=LOCAL_ACTOR)
                    self.assertEqual(
                        repository.get_operation_intent(operation_id), intent
                    )
                gateway = fake.gateway()
                plan = captures.prepare(
                    binding,
                    gateway,
                    selection=capture_fixture.ACCOUNT_SELECTION,
                    actor=LOCAL_ACTOR,
                    expected_package_revision=draft.revision,
                )
                published = CompanyCapturePublicationService(
                    scopes,
                    captures,
                    self.test_artifacts,
                    self.test_observations,
                ).publish(binding, gateway, (plan,), actor=LOCAL_ACTOR)
                self.assertIsNotNone(published.odoo_company_scope)
                receipt = CompanySourceAcceptanceReceipt(
                    project_id=published.project_id,
                    data_version_id=published.data_version_id,
                    package_revision=published.revision,
                    package_hash=published.content_hash,
                    scope_hash=published.odoo_company_scope.logical_hash,
                    generation_hash=binding.generation_hash,
                    database_scope_hash=binding.scope_hash,
                    source_binding_hash=binding.content_hash,
                    source_workspace_id=binding.workspace_id,
                    organization_id=binding.organization_id,
                    expected_data_version_revision=repository.get_data_version(
                        published.data_version_id
                    ).optimistic_revision,
                    operation_id=str(uuid4()),
                )
                args = {
                    "receipt": receipt,
                    "expected_data_version_revision": receipt.expected_data_version_revision,
                    "expected_package_revision": receipt.package_revision,
                    "operation_id": receipt.operation_id,
                    "request_hash": receipt.request_hash,
                    "actor": LOCAL_ACTOR,
                }
                # Guard the source-store-frozen / registry-draft interruption window as well.
                with self.assertRaises(SimulatedInterruption):
                    repository.freeze_company_source_package(
                        published.data_version_id,
                        **args,
                        fault=interrupt_after_store_freeze,
                    )
                self.assertIs(
                    repository.get_data_version(published.data_version_id).state,
                    DataVersionState.DRAFT,
                )
                self._assert_new_intents_blocked(
                    repository,
                    runs,
                    workspaces,
                    owner,
                    "requires the multi-company transfer workflow",
                )
                frozen = repository.freeze_company_source_package(
                    published.data_version_id, **args
                )
                self.assertIs(frozen.state, SourcePackageState.FROZEN)
                self.assertEqual(
                    repository.get_source_package(frozen.data_version_id), frozen
                )
                self.assertIs(
                    repository.get_data_version(frozen.data_version_id).state,
                    DataVersionState.FROZEN,
                )
                self._assert_new_intents_blocked(
                    repository,
                    runs,
                    workspaces,
                    owner,
                    "requires the multi-company transfer workflow",
                )
                self._assert_existing_surfaces_blocked(
                    repository,
                    scopes,
                    projects,
                    data_versions,
                    runs,
                    workspaces,
                    workspace_states,
                    projections,
                    owner,
                    frozen,
                )

    def _assert_new_intents_blocked(self, repository, runs, workspaces, owner, message):
        project = repository.get_project(owner.project_id)
        run_operation, workspace_operation = str(uuid4()), str(uuid4())
        run_count = len(repository.list_migration_runs(project.project_id))
        workspace_count = len(
            repository.list_migration_workspaces(owner.migration_run_id)
        )
        with (
            collect_duckdb_request_timings() as timing,
            count_duckdb_statements() as statements,
            self.assertRaisesRegex(MigrationFoundationError, message),
        ):
            run_local_operation_sync(
                lambda: runs.create(
                    project.project_id,
                    actor=LOCAL_ACTOR,
                    expected_workspace_revision=project.optimistic_revision,
                    data_version_id=owner.data_version_id,
                    purpose="AUTHORING",
                    label="Blocked ordinary run",
                    operation_id=run_operation,
                )
            )
        self.assertLessEqual(timing.connection_count, 2)
        self.assertLessEqual(timing.schema_check_count, 1)
        # Both lineage and schema are checked, with no read of dataset contents.
        self.assertLessEqual(len(statements), 20)
        with self.assertRaisesRegex(MigrationFoundationError, message):
            workspaces.create(
                project.project_id,
                actor=LOCAL_ACTOR,
                expected_workspace_revision=project.optimistic_revision,
                data_version_id=owner.data_version_id,
                migration_run_id=owner.migration_run_id,
                display_name="Blocked ordinary workspace",
                operation_id=workspace_operation,
            )
        for operation in (run_operation, workspace_operation):
            with self.assertRaises(MigrationNotFoundError):
                repository.get_operation_intent(operation)
        self.assertEqual(repository.get_project(project.project_id), project)
        self.assertEqual(
            len(repository.list_migration_runs(project.project_id)), run_count
        )
        self.assertEqual(
            len(repository.list_migration_workspaces(owner.migration_run_id)),
            workspace_count,
        )

    def _reserve_ordinary_intents(self, repository, owner):
        """Simulate interruption before root creation while the source is ordinary."""
        authorization = CapabilityAuthorizationPolicy()
        runs = MigrationRunService(repository, authorization)
        workspaces = MigrationWorkspaceService(repository, authorization)
        project = repository.get_project(owner.project_id)
        run_operation, workspace_operation = str(uuid4()), str(uuid4())
        with self.assertRaises(SimulatedInterruption):
            runs.create(
                project.project_id,
                actor=LOCAL_ACTOR,
                expected_workspace_revision=project.optimistic_revision,
                data_version_id=owner.data_version_id,
                purpose="AUTHORING",
                label="Interrupted run",
                operation_id=run_operation,
                fault=interrupt_after_reservation,
            )
        with self.assertRaises(SimulatedInterruption):
            workspaces.create(
                project.project_id,
                actor=LOCAL_ACTOR,
                expected_workspace_revision=project.optimistic_revision,
                data_version_id=owner.data_version_id,
                migration_run_id=owner.migration_run_id,
                display_name="Interrupted workspace",
                operation_id=workspace_operation,
                fault=interrupt_after_reservation,
            )
        return (
            (run_operation, repository.resume_migration_run_creation),
            (workspace_operation, repository.resume_migration_workspace_creation),
        )

    def _assert_existing_surfaces_blocked(
        self,
        repository,
        scopes,
        projects,
        data_versions,
        runs,
        workspaces,
        workspace_states,
        projections,
        owner,
        frozen,
    ):
        message = MULTI_COMPANY_ACCEPTED_SOURCE_MESSAGE
        (dataset,) = frozen.datasets
        projection_id = str(uuid4())
        with self.assertRaisesRegex(MigrationFoundationError, message):
            projections.materialize(
                owner.workspace_id,
                actor=LOCAL_ACTOR,
                dataset_ids=(dataset.dataset_id,),
                expected_workspace_revision=owner.optimistic_revision,
                operation_id=projection_id,
            )
        with self.assertRaises(MigrationNotFoundError):
            repository.get_operation_intent(projection_id)
        self.assertIsNone(
            repository.get_workspace_source_projection(owner.workspace_id)
        )
        with self.assertRaisesRegex(WorkspaceStateError, message):
            workspace_states.repository.get(owner.workspace_id)
        with self.assertRaisesRegex(MigrationRunPlanningError, message):
            MigrationRunPlanningService._package_selection(frozen)

        # Both ordinary integrated entry points and the materializer itself stop
        # before planning any applications or writing a durable operation intent.
        run = repository.get_migration_run(owner.migration_run_id)
        integrated = MigrationRunPlanningRepository(repository)
        for method, extra in (
            (integrated.provision_integrated_run, {}),
            (integrated.activate_test_run, {"test_binding": Mock()}),
            (integrated.activate_production_run, {"production_binding": Mock()}),
        ):
            operation = str(uuid4())
            with self.assertRaisesRegex(MigrationFoundationError, message):
                method(
                    run=run,
                    target_binding=Mock(),
                    requirement_plan=Mock(),
                    applications=(),
                    target_schema=Mock(),
                    reference_bundle=None,
                    expected_workspace_revision=repository.get_project(
                        owner.project_id
                    ).optimistic_revision,
                    operation_id=operation,
                    request_hash=frozen.content_hash,
                    actor=LOCAL_ACTOR,
                    **extra,
                )
            with self.assertRaises(MigrationNotFoundError):
                repository.get_operation_intent(operation)
        materializer = RunApplicationMaterializer(
            repository=integrated,
            source_packages=scopes.packages,
            projects=projects,
            source_projections=projections,
            workspace_states=workspace_states,
            compiler=Mock(),
        )
        with self.assertRaisesRegex(MigrationRunPlanningError, message):
            materializer.materialize(
                SimpleNamespace(run=run),
                review=Mock(),
                operation_id=str(uuid4()),
                ready_event_type="TEST_RUN_READY",
                target_workspace_state=None,
                actor=LOCAL_ACTOR,
            )

        # Ordinary restore and archive routes both read the current workbench;
        # this rejects the group before cloning caches or writing a package.
        projection_backend = Mock()
        restore = OdooSavedDataWorkspaceService(
            projects=projects,
            data_versions=data_versions,
            runs=runs,
            workspaces=workspaces,
            workspace_states=workspace_states,
            projections=projections,
            source_restarts=Mock(),
            projection_repository=projection_backend,
        )
        with self.assertRaisesRegex(WorkspaceStateError, message):
            restore.prepare_restore(
                owner.workspace_id, actor=LOCAL_ACTOR, operation_id=str(uuid4())
            )
        projection_backend.attach.assert_not_called()
        sources = Mock()
        archive = OdooSavedDataArchiveBackend(
            saved_data=SimpleNamespace(
                access=scopes.access,
                states=workspace_states,
                local_operation=run_local_operation_sync,
            ),
            workspace_factory=restore,
            sources=sources,
            schemas=Mock(),
            provenance=Mock(),
            artifacts=self.test_artifacts,
            identity_aliases=Mock(),
        )
        destination = self.test_evidence_root / "blocked.odoosave"
        with self.assertRaisesRegex(WorkspaceStateError, message):
            archive.export_version(
                SimpleNamespace(project_id=owner.project_id),
                SimpleNamespace(
                    workspace_id=owner.workspace_id,
                    data_version_id=owner.data_version_id,
                ),
                destination=destination,
                password="fictional-password",
                actor=LOCAL_ACTOR,
            )
        self.assertFalse(destination.exists())
        sources.get_source_selection.assert_not_called()

        # Even a forged ordinary projection row naming the exact accepted
        # package is unusable. The worker independently checks its source store.
        path = repository.database.workspace_store_path(
            owner.project_id, owner.workspace_id
        )
        with repository.database.connect(path) as connection:
            connection.execute(
                "INSERT INTO workspace_source_projection VALUES (1, ?, ?, ?, ?)",
                [
                    str(uuid4()),
                    frozen.content_hash,
                    utc_now().isoformat(),
                    "Fictional operator",
                ],
            )
            connection.execute(
                "INSERT INTO workspace_source_dataset VALUES (?, ?)",
                [dataset.dataset_id, dataset.snapshot_hash],
            )
        with self.assertRaisesRegex(MigrationFoundationError, message):
            repository.get_workspace_source_projection(owner.workspace_id)
        accepted = repository.get_data_version(owner.data_version_id)
        packet = PreparationWorkspace(
            project_id=owner.project_id,
            data_version_id=owner.data_version_id,
            data_version_number=accepted.version_number,
            data_version_purpose=accepted.purpose,
            migration_run_id=owner.migration_run_id,
            migration_run_purpose=run.purpose,
            workspace_id=owner.workspace_id,
            source_package_hash=frozen.content_hash,
            source_dataset_ids=(dataset.dataset_id,),
        )
        fixed = FixedMigrationWorkspaceEngineDatabase(
            repository.database.root,
            project_id=owner.project_id,
            workspace_id=owner.workspace_id,
            data_version_id=owner.data_version_id,
            migration_run_id=owner.migration_run_id,
            recipe_application_id=None,
        )
        worker = ProjectedPreparationSourceRepository(
            fixed, DerivedEntityRepository(fixed), packet
        )
        with self.assertRaisesRegex(WorkspaceStateError, message):
            worker.get_current_source_snapshots(owner.workspace_id)
