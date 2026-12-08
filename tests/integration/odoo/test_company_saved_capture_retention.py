"""Retain and reopen authenticated accepted company captures in the saved registry."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.odoo_database_binding_repository import (
    DuckDbOdooDatabaseBindingRepository,
)
from impodo.adapters.duckdb.odoo_saved_data_repository import (
    DuckDbSavedOdooDataRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.application.data_version.company_projection_admission import (
    CompanyProjectionAdmissionService,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjectionService,
)
from impodo.application.data_version.service import DataVersionService
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    SourcePackageOrigin,
    SourcePackageState,
)
from impodo.application.odoo_saved_company_data_service import (
    OdooSavedCompanyDataService,
)
from impodo.application.project.service import MigrationProjectService
from impodo.application.run.service import MigrationRunService
from impodo.application.workspace.service import MigrationWorkspaceService
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_MANIFEST_KEY,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.odoo_saved_company_data import SavedOdooCompanySetWorkflowError
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    MigrationOperationReplayError,
    utc_now,
)
from impodo.domain.shared.access import LOCAL_ACTOR, AuthorizationError, Capability
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_capture_acceptance as fixtures
from tests.integration.odoo import test_company_scoped_capture as capture_fixtures
from tests.support.database_probe import count_duckdb_statements


class SavedCompanyCaptureTests(unittest.TestCase):
    def _accepted(self, major, mode, *, custom=False):
        fixture = capture_fixtures.CompanyScopedCaptureTests()
        self.addCleanup(fixture.doCleanups)
        if custom:
            fake, scopes, captures, binding, foundation, draft = fixture.fixture(
                version=major,
                mode=mode,
                fake_factory=capture_fixtures._global_fixture,
            )
            selection = OdooCompanyCaptureSelection(fake.model, ("contextual_value",))
        else:
            fake, scopes, captures, binding, foundation, draft = fixture.fixture(
                version=major,
                mode=mode,
            )
            selection = capture_fixtures.ACCOUNT_SELECTION
        gateway = fake.gateway()
        publisher = CompanyCapturePublicationService(
            scopes,
            captures,
            fixture.test_artifacts,
            fixture.test_observations,
        )
        verifier = CompanyCaptureEvidenceVerifier(
            fixture.test_artifacts,
            fixture.test_observations,
        )

        def capture(current_binding, current_draft, selected, *, accept=True):
            plan = captures.prepare(
                current_binding,
                gateway,
                selection=selected,
                actor=LOCAL_ACTOR,
                expected_package_revision=current_draft.revision,
            )
            published = publisher.publish(
                current_binding, gateway, (plan,), actor=LOCAL_ACTOR
            )
            data = foundation.get_data_version(published.data_version_id)
            if not accept:
                return published, {
                    "actor": LOCAL_ACTOR,
                    "operation_id": str(uuid4()),
                    "expected_data_version_revision": data.optimistic_revision,
                    "expected_acceptance_request_hash": "sha256:" + "0" * 64,
                }
            frozen = scopes.accept_capture_set(
                current_binding,
                verifier,
                actor=LOCAL_ACTOR,
                expected_data_version_revision=data.optimistic_revision,
                expected_package_revision=published.revision,
                operation_id=str(uuid4()),
            )
            accepted = foundation.get_data_version(frozen.data_version_id)
            return frozen, {
                "actor": LOCAL_ACTOR,
                "operation_id": str(uuid4()),
                "expected_data_version_revision": accepted.optimistic_revision,
                "expected_acceptance_request_hash": frozen.company_acceptance.request_hash,
            }

        frozen, arguments = capture(binding, draft, selection)
        arguments["label"] = "Fictional three companies"

        def service():
            repository = DuckDbSavedOdooDataRepository(foundation.database)
            projector = CompanySourceProjectionService(
                CompanyProjectionAdmissionService(
                    foundation,
                    scopes.access,
                    scopes.bindings,
                    scopes.protected,
                    local_operation=run_local_operation_sync,
                ),
                verifier,
            )
            return OdooSavedCompanyDataService(
                repository,
                scopes.access,
                projector,
                local_operation=run_local_operation_sync,
            )

        def capture_next(*, ids=(3, 7, 9), selected=selection, accept=True):
            authorization = scopes.access.authorization
            projects = MigrationProjectService(foundation, authorization)
            versions = DataVersionService(foundation, authorization)
            runs = MigrationRunService(foundation, authorization)
            workspaces = MigrationWorkspaceService(foundation, authorization)
            project_id = binding.project_id
            project = projects.get(project_id, actor=LOCAL_ACTOR)
            data = versions.create(
                project_id,
                actor=LOCAL_ACTOR,
                expected_workspace_revision=project.optimistic_revision,
                purpose="AUTHORING",
                label="Fresh accepted capture",
            )
            project = projects.get(project_id, actor=LOCAL_ACTOR)
            run = runs.create(
                project_id,
                actor=LOCAL_ACTOR,
                expected_workspace_revision=project.optimistic_revision,
                data_version_id=data.data_version_id,
                purpose="AUTHORING",
                label="Fresh accepted capture",
            )
            project = projects.get(project_id, actor=LOCAL_ACTOR)
            workspace = workspaces.create(
                project_id,
                actor=LOCAL_ACTOR,
                expected_workspace_revision=project.optimistic_revision,
                data_version_id=data.data_version_id,
                migration_run_id=run.migration_run_id,
                display_name="Fresh accepted capture",
            )
            scopes.packages.replace_draft(
                DataVersionSourcePackage(
                    data_version_id=data.data_version_id,
                    project_id=project_id,
                    revision=1,
                    origin=SourcePackageOrigin.ODOO,
                    state=SourcePackageState.DRAFT,
                    files=(),
                    catalogs=(),
                    configurations=(),
                    datasets=(),
                    updated_at=utc_now(),
                ),
                actor=LOCAL_ACTOR,
                expected_package_revision=None,
            )
            choice = fake.choose(ids)
            ledger = DuckDbOdooDatabaseBindingRepository(foundation.database)
            generation = ledger.current(
                binding.organization_id, choice.database_scope_hash
            )
            new_binding = ledger.bind(
                OdooDatabaseBinding(
                    workspace.workspace_id,
                    project_id,
                    generation.organization_id,
                    OdooDatabaseBindingRole.SOURCE,
                    generation.scope_hash,
                    generation.generation_hash,
                    LOCAL_ACTOR.identity,
                    utc_now(),
                    str(uuid4()),
                ),
                expected_generation_hash=generation.generation_hash,
            )
            next_draft = scopes.save(
                new_binding, choice, actor=LOCAL_ACTOR, expected_package_revision=1
            )
            next_frozen, next_arguments = capture(
                new_binding, next_draft, selected, accept=accept
            )
            return new_binding, next_frozen, next_arguments

        return (
            fake,
            binding,
            foundation,
            frozen,
            service,
            arguments,
            fixture.test_artifacts,
            capture_next,
        )

    def test_retain_and_reopen_both_majors_and_routes_without_odoo(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fake, binding, foundation, frozen, service, arguments, _, _ = (
                    self._accepted(major, mode)
                )
                calls = tuple(fake.calls)
                saved = service()
                with (
                    collect_duckdb_request_timings() as retain_timings,
                    count_duckdb_statements() as retain_sql,
                ):
                    definition, version = saved.retain(
                        binding.workspace_id, **arguments
                    )
                self.assertLessEqual(retain_timings.connection_count, 6)
                self.assertLessEqual(retain_timings.schema_check_count, 6)
                self.assertLessEqual(len(retain_sql), 70)
                self.assertEqual(retain_timings.lock_retry_count, 0)
                self.assertEqual(definition.company_set_count, 3)
                self.assertEqual(definition.revision, 2)
                self.assertEqual(definition.configuration_revision, 1)
                self.assertEqual(definition.latest_version, 1)
                self.assertEqual(definition.odoo_major, int(major.split(".")[0]))
                self.assertEqual(version.row_counts, (("account.account", 4),))
                self.assertEqual(version.source_package_hash, frozen.content_hash)
                self.assertEqual(
                    version.source_scope_hash, frozen.company_acceptance.scope_hash
                )
                self.assertEqual(
                    version.acceptance_request_hash,
                    frozen.company_acceptance.request_hash,
                )
                repository = DuckDbSavedOdooDataRepository(foundation.database)
                self.assertTrue(
                    repository.retained_data_version(version.data_version_id)
                )
                self.assertEqual(
                    repository.list_definitions(definition.project_id), (definition,)
                )
                with self.assertRaisesRegex(
                    MigrationConflictError, "multi-company transfer workflow"
                ):
                    repository.create_definition(
                        replace(
                            definition,
                            saved_data_id=str(uuid4()),
                            revision=1,
                            latest_version=None,
                            config_json="{}",
                        ),
                        source_binding_hash=None,
                    )
                (summary,) = repository.list_set_summaries(
                    definition.project_id, limit=10
                )
                self.assertEqual(summary.company_set_count, 3)
                self.assertEqual(summary.captured_at, version.captured_at)

                # Use a reconstructed service against the same immutable store.
                saved = service()
                with (
                    collect_duckdb_request_timings() as reopen_timings,
                    count_duckdb_statements() as reopen_sql,
                ):
                    reopened = saved.reopen(
                        definition.project_id,
                        definition.saved_data_id,
                        1,
                        actor=LOCAL_ACTOR,
                    )
                self.assertLessEqual(reopen_timings.connection_count, 6)
                self.assertLessEqual(reopen_timings.schema_check_count, 6)
                self.assertLessEqual(len(reopen_sql), 60)
                self.assertEqual(reopened.definition, definition)
                self.assertEqual(reopened.version, version)
                self.assertEqual(
                    reopened.projection.receipt.content_hash, version.projection_hash
                )
                self.assertEqual(tuple(fake.calls), calls)

                # Singleton jobs, profiles and retirement cannot reinterpret this
                # group as ordinary source capture; aggregate listings still work.
                with self.assertRaises(SavedOdooCompanySetWorkflowError):
                    repository.get_definition(
                        definition.project_id, definition.saved_data_id
                    )
                with self.assertRaises(SavedOdooCompanySetWorkflowError):
                    repository.list_versions(
                        definition.project_id, definition.saved_data_id
                    )
                with self.assertRaises(SavedOdooCompanySetWorkflowError):
                    repository.get_version(
                        definition.project_id, definition.saved_data_id, 1
                    )
                with self.assertRaises(SavedOdooCompanySetWorkflowError):
                    repository.list_restore_profiles(
                        definition.project_id, definition.saved_data_id
                    )
                with self.assertRaises(SavedOdooCompanySetWorkflowError):
                    repository.retire_version(
                        definition.project_id,
                        definition.saved_data_id,
                        1,
                        expected_revision=definition.revision,
                        expected_version_hash=version.content_hash,
                        operation_id=str(uuid4()),
                        actor=LOCAL_ACTOR.identity,
                    )

                with (
                    collect_duckdb_request_timings() as replay_timings,
                    count_duckdb_statements() as replay_sql,
                ):
                    replay = saved.retain(binding.workspace_id, **arguments)
                self.assertEqual(replay, (definition, version))
                self.assertLessEqual(replay_timings.connection_count, 1)
                self.assertLessEqual(replay_timings.schema_check_count, 1)
                self.assertLessEqual(len(replay_sql), 8)
                self.assertEqual(tuple(fake.calls), calls)

    def test_authorization_stale_request_and_reset_fail_closed(self):
        fake, binding, foundation, frozen, service, arguments, _, _ = self._accepted(
            "20.0", "LOCAL"
        )
        calls = tuple(fake.calls)
        saved = service()
        with self.assertRaises(AuthorizationError):
            saved.retain(
                binding.workspace_id,
                **{
                    **arguments,
                    "actor": replace(
                        LOCAL_ACTOR, capabilities=frozenset({Capability.PROJECT_VIEW})
                    ),
                },
            )
        with self.assertRaises(MigrationConflictError):
            saved.retain(
                binding.workspace_id,
                **{
                    **arguments,
                    "expected_data_version_revision": arguments[
                        "expected_data_version_revision"
                    ]
                    - 1,
                },
            )
        with self.assertRaises(MigrationConflictError):
            saved.retain(
                binding.workspace_id,
                **{
                    **arguments,
                    "expected_acceptance_request_hash": "sha256:" + "0" * 64,
                },
            )
        self.assertEqual(saved.repository.list_definitions(frozen.project_id), ())
        definition, version = saved.retain(binding.workspace_id, **arguments)
        with self.assertRaises(MigrationOperationReplayError):
            saved.retain(
                binding.workspace_id,
                **{**arguments, "label": "Different requested set"},
            )
        with self.assertRaises(MigrationOperationReplayError):
            saved.retain(
                binding.workspace_id,
                **{
                    **arguments,
                    "actor": replace(
                        LOCAL_ACTOR,
                        identity=replace(
                            LOCAL_ACTOR.identity, subject_id="other-fictional-user"
                        ),
                    ),
                },
            )
        with self.assertRaises(AuthorizationError):
            saved.reopen(
                frozen.project_id,
                definition.saved_data_id,
                1,
                actor=replace(
                    LOCAL_ACTOR, capabilities=frozenset({Capability.PROJECT_VIEW})
                ),
            )
        fixtures.CompanyCaptureAcceptanceTests._declare_reset(foundation, binding)
        # Retained evidence survives a later generation declaration. A new
        # retention cannot silently bind a now-stale generation.
        self.assertEqual(
            saved.retain(binding.workspace_id, **arguments), (definition, version)
        )
        self.assertEqual(
            saved.reopen(
                frozen.project_id,
                definition.saved_data_id,
                1,
                actor=LOCAL_ACTOR,
            ).version,
            version,
        )
        with self.assertRaises(MigrationConflictError):
            saved.retain(
                binding.workspace_id, **{**arguments, "operation_id": str(uuid4())}
            )
        self.assertEqual(
            saved.repository.list_definitions(frozen.project_id), (definition,)
        )
        self.assertEqual(tuple(fake.calls), calls)

    @staticmethod
    def _refresh_arguments(definition, latest, next_arguments):
        return {
            **next_arguments,
            "expected_revision": definition.revision,
            "expected_latest_version_hash": latest.content_hash,
        }

    def test_append_complete_capture_preserves_history_and_exact_replay_both_majors_modes(
        self,
    ):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                (
                    fake,
                    binding,
                    foundation,
                    frozen,
                    service,
                    original_args,
                    _,
                    capture_next,
                ) = self._accepted(major, mode)
                saved = service()
                definition, first = saved.retain(binding.workspace_id, **original_args)
                fake.records += (
                    (
                        105,
                        "Fictional new account",
                        "expense",
                        True,
                        (7,),
                        {7: "677000"},
                    ),
                )
                fresh, next_frozen, next_args = capture_next()
                arguments = self._refresh_arguments(definition, first, next_args)
                calls = tuple(fake.calls)
                ids = (definition.project_id, definition.saved_data_id)
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    updated, second = saved.refresh(
                        *ids, fresh.workspace_id, **arguments
                    )
                self.assertLessEqual(timings.connection_count, 6)
                self.assertLessEqual(timings.schema_check_count, 6)
                self.assertLessEqual(len(sql), 80)
                self.assertEqual(timings.lock_retry_count, 0)
                self.assertEqual(updated.revision, 3)
                self.assertEqual(updated.latest_version, 2)
                self.assertEqual(
                    updated.configuration_revision, definition.configuration_revision
                )
                self.assertEqual(updated.config_json, definition.config_json)
                self.assertEqual(
                    updated.source_workspace_id, definition.source_workspace_id
                )
                self.assertEqual(second.row_counts, (("account.account", 5),))
                self.assertEqual(second.source_package_hash, next_frozen.content_hash)
                self.assertEqual(first.row_counts, (("account.account", 4),))
                self.assertEqual(first.source_package_hash, frozen.content_hash)
                self.assertNotEqual(first.data_version_id, second.data_version_id)
                self.assertEqual(second.previous_version_hash, first.content_hash)
                self.assertNotEqual(
                    first.operation_request_hash, second.operation_request_hash
                )

                # Reconstructed service: historical capture still authenticates and
                # the exact retry returns the original version, not a new capture.
                reopened = service()
                self.assertEqual(
                    reopened.reopen(*ids, 1, actor=LOCAL_ACTOR).version, first
                )
                self.assertEqual(
                    reopened.reopen(*ids, 2, actor=LOCAL_ACTOR).version, second
                )
                self.assertEqual(
                    reopened.retain(binding.workspace_id, **original_args),
                    (updated, first),
                )
                with (
                    collect_duckdb_request_timings() as replay_timing,
                    count_duckdb_statements() as replay_sql,
                ):
                    self.assertEqual(
                        reopened.refresh(*ids, fresh.workspace_id, **arguments),
                        (updated, second),
                    )
                self.assertLessEqual(replay_timing.connection_count, 1)
                self.assertLessEqual(replay_timing.schema_check_count, 1)
                self.assertLessEqual(len(replay_sql), 10)
                for invalid in (
                    {"expected_revision": updated.revision},
                    {"expected_acceptance_request_hash": "sha256:" + "0" * 64},
                    {
                        "actor": replace(
                            LOCAL_ACTOR,
                            identity=replace(
                                LOCAL_ACTOR.identity, subject_id="fictional-other"
                            ),
                        )
                    },
                ):
                    with self.assertRaises(MigrationOperationReplayError):
                        reopened.refresh(
                            *ids, fresh.workspace_id, **{**arguments, **invalid}
                        )
                with self.assertRaisesRegex(MigrationConflictError, "newly accepted"):
                    reopened.refresh(
                        *ids,
                        fresh.workspace_id,
                        **{
                            **self._refresh_arguments(updated, second, next_args),
                            "operation_id": str(uuid4()),
                        },
                    )
                self.assertEqual(
                    reopened.repository.list_definitions(updated.project_id), (updated,)
                )
                self.assertTrue(
                    reopened.repository.retained_data_version(first.data_version_id)
                )
                self.assertTrue(
                    reopened.repository.retained_data_version(second.data_version_id)
                )
                (summary,) = reopened.repository.list_set_summaries(
                    updated.project_id, limit=10
                )
                self.assertEqual(summary.latest_version, 2)
                self.assertEqual(summary.captured_at, second.captured_at)
                with self.assertRaises(SavedOdooCompanySetWorkflowError):
                    reopened.repository.list_versions(*ids)
                self.assertEqual(tuple(fake.calls), calls)

                if (major, mode) == ("20.0", "LOCAL"):
                    third_root, _, third_args = capture_next()
                    calls = tuple(fake.calls)
                    newest, third = reopened.refresh(
                        *ids,
                        third_root.workspace_id,
                        **self._refresh_arguments(updated, second, third_args),
                    )
                    self.assertEqual(newest.latest_version, 3)
                    self.assertEqual(third.previous_version_hash, second.content_hash)
                    self.assertEqual(
                        reopened.refresh(*ids, fresh.workspace_id, **arguments),
                        (newest, second),
                    )
                    self.assertEqual(
                        reopened.retain(binding.workspace_id, **original_args),
                        (newest, first),
                    )
                    self.assertEqual(
                        reopened.reopen(*ids, 2, actor=LOCAL_ACTOR).version, second
                    )
                    fixtures.CompanyCaptureAcceptanceTests._declare_reset(
                        foundation, binding
                    )
                    self.assertEqual(
                        reopened.refresh(*ids, fresh.workspace_id, **arguments),
                        (newest, second),
                    )
                    self.assertEqual(
                        reopened.reopen(*ids, 1, actor=LOCAL_ACTOR).version, first
                    )
                    self.assertEqual(tuple(fake.calls), calls)

    def test_refresh_wrong_selection_partial_and_reset_leave_previous_intact(self):
        fake, binding, foundation, _, service, arguments, _, capture_next = (
            self._accepted("20.0", "REMOTE")
        )
        saved = service()
        definition, first = saved.retain(binding.workspace_id, **arguments)
        ids = (definition.project_id, definition.saved_data_id)
        for selection_kwargs in (
            {
                "selected": OdooCompanyCaptureSelection(
                    "account.account", ("code", "name")
                )
            },
            {"ids": (3, 7)},
            {"accept": False},
        ):
            fresh, _, next_args = capture_next(**selection_kwargs)
            calls = tuple(fake.calls)
            with self.assertRaises(MigrationConflictError):
                saved.refresh(
                    *ids,
                    fresh.workspace_id,
                    **self._refresh_arguments(definition, first, next_args),
                )
            self.assertEqual(tuple(fake.calls), calls)
            self.assertEqual(
                saved.repository.get_latest_company_version(*ids), (definition, first)
            )
        fresh, _, next_args = capture_next()
        fixtures.CompanyCaptureAcceptanceTests._declare_reset(foundation, binding)
        calls = tuple(fake.calls)
        with self.assertRaises(MigrationConflictError):
            saved.refresh(
                *ids,
                fresh.workspace_id,
                **self._refresh_arguments(definition, first, next_args),
            )
        self.assertEqual(tuple(fake.calls), calls)
        new_generation, _, reset_args = capture_next()
        calls = tuple(fake.calls)
        with self.assertRaisesRegex(MigrationConflictError, "configuration changed"):
            saved.refresh(
                *ids,
                new_generation.workspace_id,
                **self._refresh_arguments(definition, first, reset_args),
            )
        self.assertEqual(tuple(fake.calls), calls)
        self.assertEqual(saved.reopen(*ids, 1, actor=LOCAL_ACTOR).version, first)
        self.assertEqual(
            saved.repository.get_latest_company_version(*ids), (definition, first)
        )

    def test_competing_refresh_cas_and_historical_operation_collision(self):
        fake, binding, _, _, service, arguments, _, capture_next = self._accepted(
            "19.0", "LOCAL"
        )
        saved = service()
        definition, first = saved.retain(binding.workspace_id, **arguments)
        ids = (definition.project_id, definition.saved_data_id)
        first_root, _, first_args = capture_next()
        second_root, _, second_args = capture_next()
        calls = tuple(fake.calls)
        original_scan = saved.projection.scan

        def competing_scan(*args, **kwargs):
            scanned = original_scan(*args, **kwargs)
            service().refresh(
                *ids,
                second_root.workspace_id,
                **self._refresh_arguments(definition, first, second_args),
            )
            return scanned

        with (
            patch.object(saved.projection, "scan", side_effect=competing_scan),
            self.assertRaises(MigrationConflictError),
        ):
            saved.refresh(
                *ids,
                first_root.workspace_id,
                **self._refresh_arguments(definition, first, first_args),
            )
        current, second = saved.repository.get_latest_company_version(*ids)
        self.assertEqual(second.workspace_id, second_root.workspace_id)
        with self.assertRaises(MigrationConflictError):
            saved.refresh(
                *ids,
                first_root.workspace_id,
                **self._refresh_arguments(current, second, first_args),
            )
        with self.assertRaises(MigrationOperationReplayError):
            saved.refresh(
                *ids,
                first_root.workspace_id,
                **{
                    **self._refresh_arguments(current, second, first_args),
                    "operation_id": arguments["operation_id"],
                },
            )
        with self.assertRaises(MigrationOperationReplayError):
            saved.refresh(
                definition.project_id,
                str(uuid4()),
                second_root.workspace_id,
                **self._refresh_arguments(definition, first, second_args),
            )
        self.assertEqual(
            saved.repository.get_latest_company_version(*ids), (current, second)
        )
        self.assertEqual(saved.reopen(*ids, 1, actor=LOCAL_ACTOR).version, first)
        self.assertEqual(tuple(fake.calls), calls)

    def test_refresh_custom_model_corrupt_root_and_stale_pointer_are_rejected(self):
        fake, binding, _, _, service, arguments, artifacts, capture_next = (
            self._accepted("20.0", "REMOTE", custom=True)
        )
        saved = service()
        definition, first = saved.retain(binding.workspace_id, **arguments)
        ids = (definition.project_id, definition.saved_data_id)
        fresh, frozen, next_args = capture_next()
        next_arguments = self._refresh_arguments(definition, first, next_args)
        calls = tuple(fake.calls)
        with patch.object(
            saved.projection, "scan", wraps=saved.projection.scan
        ) as scan:
            for invalid in (
                {"expected_revision": definition.revision + 1},
                {"expected_latest_version_hash": "sha256:" + "0" * 64},
            ):
                with self.assertRaises(MigrationConflictError):
                    saved.refresh(
                        *ids, fresh.workspace_id, **{**next_arguments, **invalid}
                    )
            scan.assert_not_called()
        with self.assertRaises(AuthorizationError):
            saved.refresh(
                *ids,
                fresh.workspace_id,
                **{
                    **next_arguments,
                    "actor": replace(
                        LOCAL_ACTOR, capabilities=frozenset({Capability.PROJECT_VIEW})
                    ),
                },
            )
        dataset = frozen.datasets[0]
        manifest = OdooCompanyCaptureManifest.from_dict(
            dataset.manifest[COMPANY_CAPTURE_MANIFEST_KEY]
        )
        with artifacts.materialize_source_snapshot(
            frozen.data_version_id,
            dataset.snapshot_storage_key,
            expected_sha256=manifest.snapshot_artifact_hash,
        ) as path:
            root_path = path
        root_path.write_bytes(b"Fictional damaged fresh company capture")
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable or changed"):
            saved.refresh(*ids, fresh.workspace_id, **next_arguments)
        self.assertEqual(saved.reopen(*ids, 1, actor=LOCAL_ACTOR).version, first)
        self.assertEqual(
            saved.repository.get_latest_company_version(*ids), (definition, first)
        )
        replacement, _, replacement_args = capture_next()
        calls = tuple(fake.calls)
        updated, second = saved.refresh(
            *ids,
            replacement.workspace_id,
            **self._refresh_arguments(definition, first, replacement_args),
        )
        self.assertEqual(updated.latest_version, 2)
        self.assertEqual(second.row_counts, (("x_custom.measure", 1),))
        self.assertEqual(tuple(fake.calls), calls)

    def test_unrelated_custom_model_reopened_and_corrupt_root_rejected(self):
        for major in ("19.0", "20.0"):
            with self.subTest(major=major):
                fake, binding, _foundation, frozen, service, arguments, artifacts, _ = (
                    self._accepted(
                        major,
                        "REMOTE",
                        custom=True,
                    )
                )
                calls = tuple(fake.calls)
                saved = service()
                definition, version = saved.retain(binding.workspace_id, **arguments)
                self.assertEqual(version.row_counts, (("x_custom.measure", 1),))
                self.assertEqual(
                    saved.reopen(
                        frozen.project_id,
                        definition.saved_data_id,
                        1,
                        actor=LOCAL_ACTOR,
                    ).version,
                    version,
                )
                dataset = frozen.datasets[0]
                manifest = OdooCompanyCaptureManifest.from_dict(
                    dataset.manifest[COMPANY_CAPTURE_MANIFEST_KEY]
                )
                with artifacts.materialize_source_snapshot(
                    frozen.data_version_id,
                    dataset.snapshot_storage_key,
                    expected_sha256=manifest.snapshot_artifact_hash,
                ) as path:
                    root_path = path
                root_path.write_bytes(b"Fictional damaged source snapshot")
                with self.assertRaisesRegex(
                    MigrationFoundationError, "unavailable or changed"
                ):
                    saved.reopen(
                        frozen.project_id,
                        definition.saved_data_id,
                        1,
                        actor=LOCAL_ACTOR,
                    )
                with self.assertRaisesRegex(
                    MigrationFoundationError, "unavailable or changed"
                ):
                    saved.retain(
                        binding.workspace_id,
                        **{**arguments, "operation_id": str(uuid4())},
                    )
                self.assertEqual(
                    saved.repository.list_definitions(frozen.project_id), (definition,)
                )
                self.assertEqual(tuple(fake.calls), calls)
