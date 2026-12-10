"""Verify retained Odoo configuration/version registry and source lineage."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import duckdb

from impodo.adapters.duckdb.migration_foundation_database import (
    MigrationFoundationDatabase,
)
from impodo.adapters.duckdb.migration_foundation_repository import (
    MigrationFoundationRepository,
)
from impodo.adapters.duckdb.odoo_saved_data_repository import (
    DuckDbSavedOdooDataRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.schema.migration_registry import (
    EXPECTED_REGISTRY_COLUMNS,
    MIGRATION_REGISTRY_VERSION,
    ensure_migration_registry_schema,
)
from impodo.adapters.saved_odoo_archive_locks import LocalSavedOdooReadLocks
from impodo.application.data_version.service import DataVersionService
from impodo.application.project.service import MigrationProjectService
from impodo.application.run.service import MigrationRunService
from impodo.application.workspace.service import MigrationWorkspaceService
from impodo.domain.odoo_saved_cleanup import (
    SavedOdooCleanupArtifact,
    SavedOdooCleanupArtifactKind,
    SavedOdooCleanupPreview,
)
from impodo.domain.odoo_saved_data import (
    SavedOdooCaptureOperation,
    SavedOdooDataDefinition,
    SavedOdooDataVersion,
    SavedOdooRestoreBinding,
    SavedOdooRestoreProfile,
)
from impodo.domain.odoo_saved_data_retention import (
    SavedOdooRetirementBlocker,
    SavedOdooVersionRetiredError,
    SavedOdooVersionUse,
    SavedOdooVersionUseKind,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    MigrationNotFoundError,
    MigrationOperationReplayError,
    MigrationStorageCompatibilityError,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from tests.support.database_probe import count_duckdb_statements

SAVED_TABLES = (
    "saved_odoo_read_holder",
    "saved_odoo_cleanup_plan",
    "saved_odoo_version_use",
    "company_group_child_context",
    "company_group_child_provision",
    "company_transfer_group_revision",
    "company_transfer_group",
    "company_transfer_group_identity",
    "saved_odoo_version_retirement",
    "saved_odoo_source_binding",
    "odoo_workspace_database_binding",
    "odoo_database_generation_current",
    "odoo_database_generation",
    "saved_odoo_capture_operation",
    "saved_odoo_restore_profile",
    "saved_odoo_restore_binding",
    "saved_odoo_data_version",
    "saved_odoo_data_configuration",
    "saved_odoo_data_definition",
    "saved_odoo_data_identity",
)


class SavedOdooDataRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = MigrationFoundationDatabase(Path(self.temporary.name))
        self.foundation = MigrationFoundationRepository(self.database)
        authorization = CapabilityAuthorizationPolicy()
        self.projects = MigrationProjectService(self.foundation, authorization)
        self.data_versions = DataVersionService(self.foundation, authorization)
        self.runs = MigrationRunService(self.foundation, authorization)
        self.workspaces = MigrationWorkspaceService(self.foundation, authorization)
        self.project = self.projects.create(
            actor=LOCAL_ACTOR,
            display_name="Clean accounting setup",
            migration_purpose="Preserve fictional data across resets",
            source_system_identity="Fictional Odoo source",
        )
        self.data_version = self.data_versions.create(
            self.project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=self._project_revision(),
            purpose="AUTHORING",
            label="Clean data",
        )
        run = self.runs.create(
            self.project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=self._project_revision(),
            data_version_id=self.data_version.data_version_id,
            purpose="AUTHORING",
            label="Capture",
        )
        self.source = self.workspaces.create(
            self.project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=self._project_revision(),
            data_version_id=self.data_version.data_version_id,
            migration_run_id=run.migration_run_id,
            display_name="Source configuration",
        )
        self.repository = DuckDbSavedOdooDataRepository(self.database)
        now = datetime.now(UTC)
        self.definition = SavedOdooDataDefinition(
            saved_data_id=str(uuid4()),
            project_id=self.project.project_id,
            label="Clean chart",
            revision=1,
            source_workspace_id=self.source.workspace_id,
            source_target_hash=content_hash("source-dev"),
            source_company_hash=content_hash("Company A"),
            odoo_major=20,
            config_json=canonical_json(
                {"models": ["account.account"], "all_fields": True}
            ),
            latest_version=None,
            created_at=now,
            updated_at=now,
        )

    def _project_revision(self) -> int:
        return self.projects.get(
            self.project.project_id, actor=LOCAL_ACTOR
        ).optimistic_revision

    def _accept_fixture_data(self) -> None:
        # Source-package acceptance is tested by the capture owner. This
        # persistence fixture establishes only the frozen registry prerequisite.
        with self.database.connect(self.database.registry_path) as connection:
            connection.execute(
                "UPDATE data_version SET state = 'FROZEN', frozen_at = ?, source_package_hash = ? WHERE data_version_id = ?",
                [datetime.now(UTC).isoformat(), content_hash("fixture-package"), self.data_version.data_version_id],
            )

    def _version(
        self, number: int = 1, configuration_revision: int = 1
    ) -> SavedOdooDataVersion:
        return SavedOdooDataVersion(
            saved_data_id=self.definition.saved_data_id,
            project_id=self.project.project_id,
            version_number=number,
            configuration_revision=configuration_revision,
            workspace_id=self.source.workspace_id,
            data_version_id=self.data_version.data_version_id,
            source_selection_hash=content_hash(f"selection-{number}"),
            manifest_hashes=(("account.account", content_hash(f"manifest-{number}")),),
            row_counts=(("account.account", 10),),
            captured_at=datetime.now(UTC),
            operation_id=str(uuid4()),
        )

    def test_capture_configuration_can_precede_data_and_revision_history_is_immutable(
        self,
    ) -> None:
        first = self.repository.create_definition(self.definition, source_binding_hash=None)
        self.assertEqual(self.repository.create_definition(self.definition, source_binding_hash=None), first)
        self.assertEqual(
            self.repository.list_versions(first.project_id, first.saved_data_id), ()
        )
        second = self.repository.save_definition(
            replace(
                first,
                label="Clean chart and tags",
                config_json='{"models":["account.account","account.account.tag"]}',
            ),
            expected_revision=first.revision,
            source_binding_hash=None,
        )
        self.assertEqual((second.revision, second.configuration_revision), (2, 2))
        self.assertEqual(
            self.repository.get_configuration(first.project_id, first.saved_data_id, 1),
            first,
        )
        self.assertEqual(
            self.repository.get_configuration(first.project_id, first.saved_data_id, 2),
            second,
        )
        self.assertEqual(
            self.repository.get_definition(first.project_id, first.saved_data_id),
            second,
        )
        with self.assertRaises(MigrationConflictError):
            self.repository.save_definition(
                replace(first, label="Stale choice"), expected_revision=1,
                source_binding_hash=None,
            )

    def test_each_supported_major_round_trips_without_a_default_alias(self) -> None:
        for major in (19, 20):
            with self.subTest(major=major):
                definition = replace(
                    self.definition, saved_data_id=str(uuid4()), odoo_major=major
                )
                self.repository.create_definition(definition, source_binding_hash=None)
                self.assertEqual(
                    self.repository.get_definition(
                        definition.project_id, definition.saved_data_id
                    ).odoo_major,
                    major,
                )

    def test_versions_publish_atomically_and_replay_without_duplicates_after_reopen(
        self,
    ) -> None:
        self.repository.create_definition(self.definition, source_binding_hash=None)
        self._accept_fixture_data()
        version = self._version()
        updated, saved = self.repository.append_version(version, expected_revision=1, source_binding_hash=None)
        self.assertEqual(
            (updated.revision, updated.configuration_revision, updated.latest_version),
            (2, 1, 1),
        )
        self.assertEqual(saved, version)
        self.assertEqual(self.repository.create_definition(self.definition, source_binding_hash=None), updated)
        with self.assertRaises(MigrationOperationReplayError):
            self.repository.create_definition(replace(self.definition, label="Different creation meaning"), source_binding_hash=None)
        reopened = DuckDbSavedOdooDataRepository(
            MigrationFoundationDatabase(self.database.root)
        )
        self.assertEqual(
            reopened.append_version(version, expected_revision=1, source_binding_hash=None), (updated, version)
        )
        self.assertEqual(
            reopened.list_versions(updated.project_id, updated.saved_data_id),
            (version,),
        )
        self.assertTrue(reopened.retained_data_version(version.data_version_id))
        self.assertEqual(
            reopened.get_version_for_operation(
                version.project_id, version.saved_data_id, version.operation_id
            ),
            version,
        )
        self.assertIsNone(
            reopened.get_version_for_operation(
                version.project_id, version.saved_data_id, str(uuid4())
            )
        )
        with self.assertRaises(MigrationOperationReplayError):
            reopened.append_version(
                replace(version, row_counts=(("account.account", 11),)),
                expected_revision=updated.revision,
                source_binding_hash=None,
            )
        self.assertEqual(
            reopened.get_definition(
                updated.project_id, updated.saved_data_id
            ).latest_version,
            1,
        )

    def test_capture_operation_reopens_exact_workspace_before_capture_acceptance(self) -> None:
        self.repository.create_definition(self.definition, source_binding_hash=None)
        operation = SavedOdooCaptureOperation(
            operation_id=str(uuid4()), project_id=self.definition.project_id,
            saved_data_id=self.definition.saved_data_id, expected_revision=1,
            configuration_revision=1, workspace_id=self.source.workspace_id,
            data_version_id=self.data_version.data_version_id, created_at=datetime.now(UTC),
        )
        self.assertIsNone(self.repository.get_capture_operation(operation.project_id, operation.saved_data_id, operation.operation_id))
        self.assertEqual(self.repository.bind_capture_operation(operation), operation)
        reopened = DuckDbSavedOdooDataRepository(MigrationFoundationDatabase(self.database.root))
        self.assertEqual(reopened.get_capture_operation(operation.project_id, operation.saved_data_id, operation.operation_id), operation)
        self.assertEqual(reopened.bind_capture_operation(operation), operation)
        self.assertTrue(reopened.retained_data_version(operation.data_version_id))
        with self.assertRaises(MigrationOperationReplayError):
            reopened.bind_capture_operation(replace(operation, workspace_id=str(uuid4())))

    def test_stale_and_incomplete_capture_cannot_replace_last_complete_version(
        self,
    ) -> None:
        self.repository.create_definition(self.definition, source_binding_hash=None)
        with self.assertRaises(MigrationFoundationError):
            self.repository.append_version(self._version(), expected_revision=1, source_binding_hash=None)
        self.assertIsNone(
            self.repository.get_definition(
                self.definition.project_id, self.definition.saved_data_id
            ).latest_version
        )
        self._accept_fixture_data()
        updated, first = self.repository.append_version(
            self._version(), expected_revision=1,
            source_binding_hash=None,
        )
        changed = self.repository.save_definition(
            replace(updated, label="Changed capture scope"),
            expected_revision=updated.revision,
            source_binding_hash=None,
        )
        with self.assertRaises(MigrationConflictError):
            self.repository.append_version(
                self._version(2), expected_revision=changed.revision,
                source_binding_hash=None,
            )
        self.assertEqual(
            self.repository.get_version(first.project_id, first.saved_data_id, 1), first
        )
        self.assertEqual(
            self.repository.get_definition(
                first.project_id, first.saved_data_id
            ).latest_version,
            1,
        )

    def test_cross_project_and_source_changes_are_rejected(self) -> None:
        definition = self.repository.create_definition(self.definition, source_binding_hash=None)
        wrong_project = str(uuid4())
        with self.assertRaises(MigrationNotFoundError):
            self.repository.get_definition(wrong_project, definition.saved_data_id)
        with self.assertRaises(MigrationFoundationError):
            self.repository.save_definition(
                replace(definition, source_target_hash=content_hash("other-database")),
                expected_revision=1,
                source_binding_hash=None,
            )
        self._accept_fixture_data()
        with self.assertRaises(MigrationNotFoundError):
            self.repository.append_version(
                replace(self._version(), project_id=wrong_project), expected_revision=1,
                source_binding_hash=None,
            )

    def test_restore_binding_preserves_source_and_requires_fresh_matching_lineage(
        self,
    ) -> None:
        self.repository.create_definition(self.definition, source_binding_hash=None)
        self._accept_fixture_data()
        _updated, version = self.repository.append_version(
            self._version(), expected_revision=1,
            source_binding_hash=None,
        )
        run = self.runs.create(
            self.project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=self._project_revision(),
            data_version_id=version.data_version_id,
            purpose="AUTHORING",
            label="Restore",
        )
        workspace = self.workspaces.create(
            self.project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=self._project_revision(),
            data_version_id=version.data_version_id,
            migration_run_id=run.migration_run_id,
            display_name="Fresh destination restore",
        )
        binding = SavedOdooRestoreBinding(
            project_id=self.project.project_id,
            workspace_id=workspace.workspace_id,
            saved_data_id=version.saved_data_id,
            version_number=1,
            source_workspace_id=version.workspace_id,
            data_version_id=version.data_version_id,
            generation_id=str(uuid4()),
            created_at=datetime.now(UTC),
        )
        self.assertIsNone(self.repository.get_restore_binding(workspace.workspace_id))
        self.assertEqual(self.repository.bind_restore(binding), binding)
        self.assertEqual(self.repository.bind_restore(binding), binding)
        self.assertEqual(
            self.repository.get_restore_binding(workspace.workspace_id), binding
        )
        self.assertEqual(
            self.repository.get_restore_binding_for_generation(
                binding.project_id, binding.saved_data_id, binding.generation_id,
            ),
            binding,
        )
        self.assertIsNone(self.repository.get_restore_binding_for_generation(
            binding.project_id, binding.saved_data_id, str(uuid4()),
        ))
        self.assertEqual(self.repository.list_restore_bindings(binding.project_id, binding.saved_data_id), (binding,))
        self.assertEqual(self.repository.list_restore_bindings(binding.project_id, binding.saved_data_id, offset=1), ())
        self.assertEqual(self.repository.list_project_restore_bindings(binding.project_id), (binding,))
        self.assertEqual(self.repository.list_project_restore_bindings(binding.project_id, offset=1), ())
        self.assertEqual(self.repository.list_project_restore_bindings(str(uuid4())), ())
        with self.assertRaises(MigrationOperationReplayError):
            self.repository.bind_restore(replace(binding, generation_id=str(uuid4())))

    def test_corrupt_saved_content_is_rejected_instead_of_reused(self) -> None:
        self.repository.create_definition(self.definition, source_binding_hash=None)
        with self.database.connect(self.database.registry_path) as connection:
            connection.execute(
                "UPDATE saved_odoo_data_definition SET content_hash = ?",
                [content_hash("tampered")],
            )
        with self.assertRaises(MigrationStorageCompatibilityError):
            self.repository.get_definition(
                self.definition.project_id, self.definition.saved_data_id
            )

    def test_configuration_rejects_credentials_and_lists_have_explicit_bounds(
        self,
    ) -> None:
        with self.assertRaises(MigrationFoundationError):
            replace(self.definition, config_json='{"nested":{"api_key":"secret"}}')
        with self.assertRaises(MigrationFoundationError):
            self.repository.list_definitions(self.definition.project_id, limit=501)
        self.repository.create_definition(self.definition, source_binding_hash=None)
        self.assertEqual(
            self.repository.list_definitions(self.definition.project_id, limit=1),
            (self.definition,),
        )
        self.assertEqual(
            self.repository.list_definitions(
                self.definition.project_id, limit=1, offset=1
            ),
            (),
        )

    def test_configuration_page_uses_one_registry_owner_and_bounded_sql(self) -> None:
        for index in range(3):
            self.repository.create_definition(
                replace(
                    self.definition,
                    saved_data_id=str(uuid4()),
                    label=f"Saved set {index}",
                ),
                source_binding_hash=None,
            )
        with (
            collect_duckdb_request_timings() as timings,
            count_duckdb_statements() as statements,
        ):
            records = self.repository.list_definitions(
                self.definition.project_id, limit=3
            )
        self.assertEqual(len(records), 3)
        self.assertEqual(timings.connection_count, 1)
        self.assertEqual(timings.schema_check_count, 1)
        # One current-schema check uses four statements. Listing performs
        # one bulk SELECT regardless of the number of saved configurations.
        self.assertLessEqual(len(statements), 5)

    def test_retained_versions_block_project_deletion_before_artifacts_move(self) -> None:
        self.repository.create_definition(self.definition, source_binding_hash=None)
        self._accept_fixture_data()
        _definition, version = self.repository.append_version(self._version(), expected_revision=1, source_binding_hash=None)
        source_directory = self.database.workspace_directory(self.project.project_id, self.source.workspace_id)
        self.assertTrue(source_directory.is_dir())

        with (
            patch.object(self.foundation, "_stage_project_directories", side_effect=AssertionError("Retained source must not be staged")),
            self.assertRaisesRegex(MigrationConflictError, "saved Odoo data for future restores"),
        ):
            self.projects.delete(
                self.project.project_id, actor=LOCAL_ACTOR,
                expected_revision=self._project_revision(),
            )

        self.assertTrue(source_directory.is_dir())
        self.assertEqual(self.repository.get_version(version.project_id, version.saved_data_id, 1), version)
        self.assertIsNotNone(self.projects.get(self.project.project_id, actor=LOCAL_ACTOR))

    def test_empty_saved_configuration_does_not_block_normal_project_deletion(self) -> None:
        self.repository.create_definition(self.definition, source_binding_hash=None)
        self.projects.delete(
            self.project.project_id, actor=LOCAL_ACTOR,
            expected_revision=self._project_revision(),
        )
        with self.assertRaises(MigrationNotFoundError):
            self.projects.get(self.project.project_id, actor=LOCAL_ACTOR)

    def test_restore_profiles_remember_portable_choices_with_cas_and_project_scope(
        self,
    ) -> None:
        self.repository.create_definition(self.definition, source_binding_hash=None)
        now = datetime.now(UTC)
        profile = SavedOdooRestoreProfile(
            profile_id=str(uuid4()),
            project_id=self.project.project_id,
            saved_data_id=self.definition.saved_data_id,
            label="Test database",
            revision=1,
            connection_mode="REMOTE",
            base_url="https://odoo.example.test",
            database="odoo-test",
            company_name="Company A",
            credential_workspace_id=self.source.workspace_id,
            settings_json='{"field_policies":{"account.account.name":"USE_SAVED"}}',
            created_at=now,
            updated_at=now,
        )
        self.assertEqual(
            self.repository.save_restore_profile(profile, expected_revision=None),
            profile,
        )
        self.assertEqual(
            self.repository.save_restore_profile(profile, expected_revision=None),
            profile,
        )
        self.assertEqual(
            self.repository.list_restore_profiles(
                profile.project_id, profile.saved_data_id
            ),
            (profile,),
        )
        changed = replace(
            profile,
            settings_json='{"field_policies":{"account.account.name":"KEEP_DESTINATION"}}',
        )
        updated = self.repository.save_restore_profile(changed, expected_revision=1)
        self.assertEqual(updated.revision, 2)
        reopened = DuckDbSavedOdooDataRepository(
            MigrationFoundationDatabase(self.database.root)
        )
        self.assertEqual(
            reopened.get_restore_profile(
                profile.project_id, profile.saved_data_id, profile.profile_id
            ),
            updated,
        )
        with self.assertRaises(MigrationConflictError):
            reopened.save_restore_profile(changed, expected_revision=1)
        with self.assertRaises(MigrationNotFoundError):
            reopened.get_restore_profile(
                str(uuid4()), profile.saved_data_id, profile.profile_id
            )
        with self.assertRaises(MigrationFoundationError):
            replace(profile, settings_json='{"api_key":"must not be stored"}')


    def test_imported_profiles_publish_in_one_registry_batch_and_preserve_local_edits(
        self,
    ):
        original = self.repository.create_definition(
            self.definition, source_binding_hash=None
        )
        self._accept_fixture_data()
        definition, _version = self.repository.append_version(
            self._version(),
            expected_revision=original.revision,
            source_binding_hash=None,
        )
        now = datetime.now(UTC)
        profiles = tuple(
            SavedOdooRestoreProfile(
                profile_id=str(uuid4()),
                project_id=definition.project_id,
                saved_data_id=definition.saved_data_id,
                label=f"Imported destination {index}",
                revision=1,
                connection_mode="REMOTE",
                base_url="https://odoo.example.test",
                database="odoo-test",
                company_name="Fictional company",
                credential_workspace_id=None,
                settings_json='{"keys":{"x.fixture":["name"]}}',
                created_at=now,
                updated_at=now,
            )
            for index in range(12)
        )
        identifiers = tuple(item.profile_id for item in profiles)
        with (
            count_duckdb_statements() as statements,
            collect_duckdb_request_timings() as timings,
        ):
            self.repository.save_imported_restore_profiles(definition, profiles)
        self.assertEqual((timings.connection_count, timings.schema_check_count), (1, 1))
        # Four schema statements, exact definition and one bounded ID lookup.
        # The insert uses one executemany batch (not included by this probe).
        self.assertLessEqual(len(statements), 6)
        with (
            count_duckdb_statements() as statements,
            collect_duckdb_request_timings() as timings,
        ):
            found = self.repository.existing_restore_profile_ids(
                definition.project_id, definition.saved_data_id, identifiers
            )
        self.assertEqual(found, frozenset(identifiers))
        self.assertEqual((timings.connection_count, timings.schema_check_count), (1, 1))
        self.assertLessEqual(len(statements), 6)
        changed = self.repository.save_restore_profile(
            replace(profiles[0], label="Locally changed destination"),
            expected_revision=1,
        )
        self.repository.save_imported_restore_profiles(definition, profiles)
        self.assertEqual(
            self.repository.get_restore_profile(
                definition.project_id, definition.saved_data_id, changed.profile_id
            ),
            changed,
        )
        self.assertEqual(
            len(
                self.repository.list_restore_profiles(
                    definition.project_id, definition.saved_data_id
                )
            ),
            12,
        )
        missing_profile = replace(profiles[0], profile_id=str(uuid4()))
        with self.assertRaises(MigrationConflictError):
            self.repository.save_imported_restore_profiles(
                replace(definition, label="Stale source"), (missing_profile,)
            )
        self.assertNotIn(
            missing_profile.profile_id,
            self.repository.existing_restore_profile_ids(
                definition.project_id,
                definition.saved_data_id,
                (missing_profile.profile_id,),
            ),
        )
        other = self.repository.create_definition(
            replace(original, saved_data_id=str(uuid4())), source_binding_hash=None
        )
        with self.assertRaises(MigrationOperationReplayError):
            self.repository.existing_restore_profile_ids(
                other.project_id, other.saved_data_id, (identifiers[0],)
            )


    def _isolated_retirement_capture(self, definition, number, *, close=True):
        project = definition.project_id
        data = self.data_versions.create(
            project, actor=LOCAL_ACTOR,
            expected_workspace_revision=self._project_revision(),
            purpose="AUTHORING", label=f"Isolated capture {number}",
        )
        run = self.runs.create(
            project, actor=LOCAL_ACTOR,
            expected_workspace_revision=self._project_revision(),
            data_version_id=data.data_version_id, purpose="AUTHORING",
            label="Capture",
        )
        workspace = self.workspaces.create(
            project, actor=LOCAL_ACTOR,
            expected_workspace_revision=self._project_revision(),
            data_version_id=data.data_version_id, migration_run_id=run.migration_run_id,
            display_name="Isolated capture",
        )
        with self.database.connect(self.database.registry_path) as connection:
            connection.execute(
                """UPDATE data_version SET state = 'FROZEN', frozen_at = ?, source_package_hash = ?
                   WHERE data_version_id = ?""",
                [datetime.now(UTC).isoformat(), content_hash("fixture"), data.data_version_id],
            )
        if close:
            self.workspaces.close(
                workspace.workspace_id, actor=LOCAL_ACTOR,
                expected_revision=workspace.optimistic_revision,
            )
        version = replace(
            self._version(number), saved_data_id=definition.saved_data_id,
            workspace_id=workspace.workspace_id, data_version_id=data.data_version_id,
        )
        return self.repository.append_version(
            version, expected_revision=definition.revision, source_binding_hash=None,
        )

    def test_retirement_is_durable_fenced_and_keeps_numbers_and_payload(self):
        for major in (19, 20):
            with self.subTest(major=major):
                definition = self.repository.create_definition(
                    replace(self.definition, saved_data_id=str(uuid4()), odoo_major=major),
                    source_binding_hash=None,
                )
                definition, older = self._isolated_retirement_capture(definition, 1)
                definition, latest = self._isolated_retirement_capture(definition, 2)
                identity = (definition.project_id, definition.saved_data_id)
                request = {
                    "expected_revision": definition.revision,
                    "expected_version_hash": older.content_hash,
                    "operation_id": str(uuid4()), "actor": LOCAL_ACTOR.identity,
                }
                with self.assertRaisesRegex(MigrationConflictError, "latest saved version"):
                    self.repository.retire_version(
                        *identity, 2, **{**request, "expected_version_hash": latest.content_hash}
                    )
                with self.assertRaisesRegex(MigrationConflictError, "Saved version changed"):
                    self.repository.retire_version(
                        *identity, 1, **{**request, "expected_version_hash": latest.content_hash}
                    )
                with collect_duckdb_request_timings() as timings, count_duckdb_statements() as statements:
                    retirement = self.repository.retire_version(*identity, 1, **request)
                self.assertEqual((timings.connection_count, timings.schema_check_count), (1, 1))
                self.assertLessEqual(len(statements), 14)
                self.assertEqual(timings.lock_retry_count, 0)
                reopened = DuckDbSavedOdooDataRepository(MigrationFoundationDatabase(self.database.root))
                self.assertEqual(reopened.retire_version(*identity, 1, **request), retirement)
                self.assertEqual(reopened.list_versions(*identity), (latest,))
                self.assertTrue(reopened.retained_data_version(older.data_version_id))
                self.assertTrue(self.database.data_version_store_path(
                    definition.project_id, older.data_version_id
                ).is_file())
                with self.assertRaises(SavedOdooVersionRetiredError):
                    reopened.get_version(*identity, 1)
                with self.assertRaises(SavedOdooVersionRetiredError):
                    reopened.get_version_for_operation(*identity, older.operation_id)
                with self.assertRaises(SavedOdooVersionRetiredError):
                    reopened.append_version(
                        older, expected_revision=definition.revision, source_binding_hash=None
                    )
                with self.assertRaises(SavedOdooVersionRetiredError):
                    self.runs.create(
                        identity[0], actor=LOCAL_ACTOR,
                        expected_workspace_revision=self._project_revision(),
                        data_version_id=older.data_version_id, purpose="AUTHORING", label="Denied",
                    )
                with self.assertRaises(SavedOdooVersionRetiredError):
                    self.data_versions.create(
                        identity[0], actor=LOCAL_ACTOR,
                        expected_workspace_revision=self._project_revision(),
                        parent_data_version_id=older.data_version_id, purpose="AUTHORING",
                        label="Denied child",
                    )
                retained = reopened.get_definition(*identity)
                self.assertEqual(retained.latest_version, 2)
                self.assertEqual(retained.revision, definition.revision + 1)
                newest, version = self._isolated_retirement_capture(retained, 3)
                self.assertEqual(newest.latest_version, 3)
                self.assertEqual(reopened.list_versions(*identity), (version, latest))

    def test_retirement_rechecks_active_references_before_creating_receipt(self):
        definition = self.repository.create_definition(self.definition, source_binding_hash=None)
        definition, older = self._isolated_retirement_capture(definition, 1, close=False)
        definition, _ = self._isolated_retirement_capture(definition, 2)
        request = {
            "expected_revision": definition.revision, "expected_version_hash": older.content_hash,
            "operation_id": str(uuid4()), "actor": LOCAL_ACTOR.identity,
        }
        with self.assertRaisesRegex(MigrationConflictError, "still has"):
            self.repository.retire_version(
                definition.project_id, definition.saved_data_id, 1, **request
            )
        self.assertEqual(self.repository.get_version(
            definition.project_id, definition.saved_data_id, 1
        ), older)
        self.workspaces.close(
            older.workspace_id, actor=LOCAL_ACTOR,
            expected_revision=self.workspaces.get(older.workspace_id, actor=LOCAL_ACTOR).optimistic_revision,
        )
        self.runs.create(
            definition.project_id, actor=LOCAL_ACTOR,
            expected_workspace_revision=self._project_revision(),
            data_version_id=older.data_version_id, purpose="AUTHORING", label="Referenced",
        )
        with self.assertRaisesRegex(MigrationConflictError, "still has"):
            self.repository.retire_version(
                definition.project_id, definition.saved_data_id, 1, **request
            )
        self.assertEqual(self.repository.get_definition(definition.project_id, definition.saved_data_id), definition)

    def test_materializing_read_claims_fence_retirement_across_reopen(self):
        for major in (19, 20):
            with self.subTest(major=major):
                definition = self.repository.create_definition(
                    replace(self.definition, saved_data_id=str(uuid4()), odoo_major=major),
                    source_binding_hash=None,
                )
                definition, older = self._isolated_retirement_capture(definition, 1)
                definition, latest = self._isolated_retirement_capture(definition, 2)
                identity = (definition.project_id, definition.saved_data_id)
                request = {
                    "expected_revision": definition.revision,
                    "expected_version_hash": older.content_hash,
                    "operation_id": str(uuid4()), "actor": LOCAL_ACTOR.identity,
                }
                with collect_duckdb_request_timings() as timings, count_duckdb_statements() as statements:
                    comparison = self.repository.acquire_version_uses(
                        (older, latest), kind=SavedOdooVersionUseKind.COMPARISON, actor=LOCAL_ACTOR.identity,
                    )
                self.assertEqual((timings.connection_count, timings.schema_check_count), (1, 1))
                self.assertLessEqual(len(statements), 15)
                self.assertEqual(timings.lock_retry_count, 0)
                archive = self.repository.acquire_version_uses(
                    (older,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=LOCAL_ACTOR.identity,
                )
                self.assertNotEqual(comparison[0].use_id, archive[0].use_id)
                reopened = DuckDbSavedOdooDataRepository(MigrationFoundationDatabase(self.database.root))
                with (
                    patch("impodo.adapters.duckdb.odoo_saved_data_repository.utc_now",
                          return_value=datetime(2050, 1, 1, tzinfo=UTC)),
                    self.assertRaisesRegex(MigrationConflictError, "protected saved-data read"),
                ):
                    reopened.retire_version(*identity, 1, **request)
                self.assertIn(
                    SavedOdooRetirementBlocker.PROTECTED_USE,
                    reopened.retention_impact_references(older).retirement_blockers,
                )
                other_actor = replace(LOCAL_ACTOR.identity, subject_id="other-user")
                with self.assertRaises(MigrationConflictError):
                    reopened.release_version_uses(comparison, actor=other_actor)
                altered = replace(comparison[1], version_hash=content_hash("wrong version"))
                with self.assertRaises(MigrationConflictError):
                    reopened.release_version_uses((comparison[0], altered), actor=LOCAL_ACTOR.identity)
                self.assertIn(
                    SavedOdooRetirementBlocker.PROTECTED_USE,
                    reopened.retention_impact_references(latest).retirement_blockers,
                )
                with collect_duckdb_request_timings() as timings, count_duckdb_statements() as statements:
                    reopened.release_version_uses(comparison, actor=LOCAL_ACTOR.identity)
                self.assertEqual((timings.connection_count, timings.schema_check_count), (1, 1))
                self.assertLessEqual(len(statements), 8)
                reopened.release_version_uses(comparison, actor=LOCAL_ACTOR.identity)
                with self.assertRaisesRegex(MigrationConflictError, "protected saved-data read"):
                    reopened.retire_version(*identity, 1, **request)
                reopened.release_version_uses(archive, actor=LOCAL_ACTOR.identity)
                reopened.retire_version(*identity, 1, **request)
                with self.assertRaises(SavedOdooVersionRetiredError):
                    reopened.acquire_version_uses(
                        (latest, older), kind=SavedOdooVersionUseKind.COMPARISON, actor=LOCAL_ACTOR.identity,
                    )
                self.assertNotIn(
                    SavedOdooRetirementBlocker.PROTECTED_USE,
                    reopened.retention_impact_references(latest).retirement_blockers,
                )
                self.assertTrue(reopened.retained_data_version(older.data_version_id))

    def test_claim_admission_and_retirement_share_exact_write_conflict(self):
        definition = self.repository.create_definition(self.definition, source_binding_hash=None)
        definition, older = self._isolated_retirement_capture(definition, 1)
        definition, _ = self._isolated_retirement_capture(definition, 2)
        identity = (definition.project_id, definition.saved_data_id)
        request = {
            "expected_revision": definition.revision, "expected_version_hash": older.content_hash,
            "operation_id": str(uuid4()), "actor": LOCAL_ACTOR.identity,
        }
        competing = DuckDbSavedOdooDataRepository(self.database)
        original = self.repository._workspace
        def acquire_then_retire(*args, **kwargs):
            original(*args, **kwargs)
            if kwargs.get("admit"):
                with self.assertRaises(MigrationConflictError):
                    competing.retire_version(*identity, 1, **request)
        with patch.object(self.repository, "_workspace", side_effect=acquire_then_retire):
            claims = self.repository.acquire_version_uses(
                (older,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=LOCAL_ACTOR.identity,
            )
        self.assertEqual(self.repository.get_version(*identity, 1), older)
        self.repository.release_version_uses(claims, actor=LOCAL_ACTOR.identity)
        original_competing = competing._workspace
        def retire_then_acquire(*args, **kwargs):
            original_competing(*args, **kwargs)
            if kwargs.get("admit"):
                with self.assertRaises(MigrationConflictError):
                    self.repository.acquire_version_uses(
                        (older,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=LOCAL_ACTOR.identity,
                    )
        with patch.object(competing, "_workspace", side_effect=retire_then_acquire):
            competing.retire_version(*identity, 1, **request)
        with self.assertRaises(SavedOdooVersionRetiredError):
            self.repository.acquire_version_uses(
                (older,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=LOCAL_ACTOR.identity,
            )


    def test_interrupted_run_admission_cannot_create_after_retirement(self):
        definition = self.repository.create_definition(self.definition, source_binding_hash=None)
        definition, older = self._isolated_retirement_capture(definition, 1)
        definition, _ = self._isolated_retirement_capture(definition, 2)
        identity = (definition.project_id, definition.saved_data_id)
        operation_id = str(uuid4())

        def retire_after_reservation(stage):
            if stage == "INTENT_RESERVED":
                self.repository.retire_version(
                    *identity, 1, expected_revision=definition.revision,
                    expected_version_hash=older.content_hash, operation_id=str(uuid4()),
                    actor=LOCAL_ACTOR.identity,
                )

        with self.assertRaises(MigrationConflictError):
            self.runs.create(
                identity[0], actor=LOCAL_ACTOR,
                expected_workspace_revision=self._project_revision(),
                data_version_id=older.data_version_id, purpose="AUTHORING",
                label="Interrupted admission", operation_id=operation_id,
                fault=retire_after_reservation,
            )
        with self.assertRaises(SavedOdooVersionRetiredError):
            self.foundation.resume_migration_run_creation(operation_id, actor=LOCAL_ACTOR)
        self.assertEqual(
            sum(run.data_version_id == older.data_version_id for run in self.runs.list(identity[0], actor=LOCAL_ACTOR)),
            1,
        )

    def test_v5_retained_versions_survive_upgrade_to_retirement_schema(self):
        definition = self.repository.create_definition(self.definition, source_binding_hash=None)
        definition, version = self._isolated_retirement_capture(definition, 1)
        with self.database.connect(self.database.registry_path) as connection:
            connection.execute("DROP TABLE saved_odoo_read_holder")
            connection.execute("DROP TABLE saved_odoo_cleanup_plan")
            connection.execute("DROP TABLE saved_odoo_version_use")
            connection.execute("DROP TABLE company_group_child_context")
            connection.execute("DROP TABLE company_group_child_provision")
            connection.execute("DROP TABLE company_transfer_group_revision")
            connection.execute("DROP TABLE company_transfer_group")
            connection.execute("DROP TABLE company_transfer_group_identity")
            connection.execute("DROP TABLE saved_odoo_version_retirement")
            connection.execute("UPDATE schema_version SET version = 5")
        reopened = DuckDbSavedOdooDataRepository(MigrationFoundationDatabase(self.database.root))
        identity = (definition.project_id, definition.saved_data_id)
        self.assertEqual(reopened.get_definition(*identity), definition)
        self.assertEqual(reopened.get_version(*identity, 1), version)
        self.assertTrue(reopened.retained_data_version(version.data_version_id))

    def test_v8_retained_versions_survive_upgrade_to_durable_usage_schema(self):
        definition = self.repository.create_definition(self.definition, source_binding_hash=None)
        definition, version = self._isolated_retirement_capture(definition, 1)
        with self.database.connect(self.database.registry_path) as connection:
            connection.execute("DROP TABLE saved_odoo_read_holder")
            connection.execute("DROP TABLE saved_odoo_cleanup_plan")
            connection.execute("DROP TABLE saved_odoo_version_use")
            connection.execute("UPDATE schema_version SET version = 8")
        reopened = DuckDbSavedOdooDataRepository(MigrationFoundationDatabase(self.database.root))
        identity = (definition.project_id, definition.saved_data_id)
        self.assertEqual(reopened.get_definition(*identity), definition)
        self.assertEqual(reopened.get_version(*identity, 1), version)
        claims = reopened.acquire_version_uses(
            (version,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=LOCAL_ACTOR.identity,
        )
        reopened.release_version_uses(claims, actor=LOCAL_ACTOR.identity)
        self.assertNotIn(
            SavedOdooRetirementBlocker.PROTECTED_USE,
            reopened.retention_impact_references(version).retirement_blockers,
        )
        with reopened.database.connect(reopened.database.registry_path) as connection:
            self.assertEqual(
                connection.execute("SELECT * FROM schema_migration").fetchall(),
                [(8, 9, "saved-odoo-version-use-v9"), (9, 10, "saved-odoo-cleanup-plan-v10"), (10, 11, "saved-odoo-archive-holder-v11"), (11, 12, "saved-odoo-read-holder-batch-v12")],
            )

    def test_retired_cleanup_review_is_exact_durable_and_never_unpins(self):
        for major in (19, 20):
            with self.subTest(major=major):
                definition = self.repository.create_definition(
                    replace(self.definition, saved_data_id=str(uuid4()), odoo_major=major),
                    source_binding_hash=None,
                )
                definition, older = self._isolated_retirement_capture(definition, 1)
                definition, latest = self._isolated_retirement_capture(definition, 2)
                identity = (definition.project_id, definition.saved_data_id)
                with self.assertRaisesRegex(MigrationConflictError, "previously retired"):
                    self.repository.retired_cleanup_context(*identity, 1)
                receipt = self.repository.retire_version(
                    *identity, 1, expected_revision=definition.revision,
                    expected_version_hash=older.content_hash, operation_id=str(uuid4()),
                    actor=LOCAL_ACTOR.identity,
                )
                # A legacy/interrupted reader that survived earlier retirement
                # tooling must block even a metadata-only cleanup assessment.
                interrupted = SavedOdooVersionUse.for_version(
                    older, use_id=str(uuid4()), actor=LOCAL_ACTOR.identity,
                    kind=SavedOdooVersionUseKind.ARCHIVE, acquired_at=datetime.now(UTC),
                )
                with self.database.connect(self.database.registry_path) as connection:
                    connection.execute(
                        "INSERT INTO saved_odoo_version_use VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                        [interrupted.use_id, interrupted.project_id, interrupted.saved_data_id,
                         interrupted.version_number, interrupted.data_version_id,
                         canonical_json(asdict(interrupted)), interrupted.content_hash],
                    )
                with self.assertRaisesRegex(MigrationConflictError, "protected saved-data read"):
                    self.repository.retired_cleanup_context(*identity, 1)
                self.repository.release_version_uses((interrupted,), actor=LOCAL_ACTOR.identity)
                self.assertEqual(self.repository.list_retired_versions(*identity), (1,))
                cleanup_context = self.repository.retired_cleanup_context(*identity, 1)
                self.assertEqual(cleanup_context.retirement_hash, receipt.content_hash)
                self.assertEqual(cleanup_context.version_hash, older.content_hash)
                self.assertEqual(cleanup_context.reference_counts[8], 0)
                artifacts = tuple(
                    SavedOdooCleanupArtifact(
                        digest, kind, f"fixture-{kind.value.lower()}", content_hash(kind.value), 100,
                    )
                    for _, digest in older.manifest_hashes
                    for kind in (SavedOdooCleanupArtifactKind.ORIGINS, SavedOdooCleanupArtifactKind.VALUES)
                )
                preview = SavedOdooCleanupPreview(cleanup_context, artifacts)
                operation = str(uuid4())
                with collect_duckdb_request_timings() as timings, count_duckdb_statements() as statements:
                    plan = self.repository.record_retired_cleanup_plan(
                        preview, operation_id=operation, actor=LOCAL_ACTOR.identity,
                    )
                self.assertEqual((timings.connection_count, timings.schema_check_count), (1, 1))
                self.assertLessEqual(len(statements), 18)
                reopened = DuckDbSavedOdooDataRepository(MigrationFoundationDatabase(self.database.root))
                self.assertEqual(reopened.get_retired_cleanup_plan(*identity, 1, operation), plan)
                self.assertEqual(
                    reopened.record_retired_cleanup_plan(preview, operation_id=operation, actor=LOCAL_ACTOR.identity),
                    plan,
                )
                with self.assertRaises(MigrationOperationReplayError):
                    reopened.record_retired_cleanup_plan(
                        preview, operation_id=operation,
                        actor=replace(LOCAL_ACTOR.identity, subject_id="different"),
                    )
                with self.assertRaises(MigrationOperationReplayError):
                    reopened.record_retired_cleanup_plan(
                        replace(preview, artifacts=(replace(artifacts[0], recorded_bytes=101), artifacts[1])),
                        operation_id=operation, actor=LOCAL_ACTOR.identity,
                    )
                self.assertTrue(reopened.retained_data_version(older.data_version_id))
                self.assertTrue(self.database.data_version_store_path(
                    definition.project_id, older.data_version_id,
                ).is_file())
                with self.assertRaises(SavedOdooVersionRetiredError):
                    reopened.get_version(*identity, 1)
                definition = reopened.get_definition(*identity)
                self._isolated_retirement_capture(definition, 3)
                self.assertNotEqual(reopened.retired_cleanup_context(*identity, 1), cleanup_context)
                with self.assertRaisesRegex(MigrationConflictError, "review changed"):
                    reopened.record_retired_cleanup_plan(
                        preview, operation_id=str(uuid4()), actor=LOCAL_ACTOR.identity,
                    )
                # The old record remains available as historical evidence,
                # not a current or reusable removal authorization.
                self.assertEqual(reopened.get_retired_cleanup_plan(*identity, 1, operation), plan)
                self.assertEqual(reopened.get_version(*identity, 2), latest)

    def test_v9_upgrade_preserves_outstanding_claim(self):
        definition = self.repository.create_definition(self.definition, source_binding_hash=None)
        definition, version = self._isolated_retirement_capture(definition, 1)
        claim = self.repository.acquire_version_uses(
            (version,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=LOCAL_ACTOR.identity,
        )
        with self.database.connect(self.database.registry_path) as connection:
            connection.execute("DROP TABLE saved_odoo_read_holder")
            connection.execute("DROP TABLE saved_odoo_cleanup_plan")
            connection.execute("UPDATE schema_version SET version = 9")
        reopened = DuckDbSavedOdooDataRepository(MigrationFoundationDatabase(self.database.root))
        self.assertEqual(reopened.retention_impact_references(version).protected_use_count, 1)
        evidence, = reopened.list_read_uses(definition.project_id, definition.saved_data_id, 1)
        self.assertEqual(evidence.claim, claim[0])
        self.assertIsNone(evidence.holder)
        with self.assertRaises(MigrationConflictError):
            reopened.recover_read_use(evidence, actor=LOCAL_ACTOR.identity)
        self.assertEqual(reopened.retention_impact_references(version).protected_use_count, 1)
        reopened.release_version_uses(claim, actor=LOCAL_ACTOR.identity)
        self.assertEqual(reopened.retention_impact_references(version).protected_use_count, 0)
        with reopened.database.connect(reopened.database.registry_path) as connection:
            self.assertEqual(
                connection.execute("SELECT * FROM schema_migration").fetchall(),
                [(9, 10, "saved-odoo-cleanup-plan-v10"), (10, 11, "saved-odoo-archive-holder-v11"), (11, 12, "saved-odoo-read-holder-batch-v12")],
            )

    def test_proven_comparison_terminal_guard_is_atomic_and_does_not_add_a_query(self):
        definition = self.repository.create_definition(self.definition, source_binding_hash=None)
        definition, first = self._isolated_retirement_capture(definition, 1)
        definition, second = self._isolated_retirement_capture(definition, 2)
        actor = LOCAL_ACTOR.identity
        identity = (definition.project_id, definition.saved_data_id)
        authority = LocalSavedOdooReadLocks(self.database.root)
        with authority.create() as holder:
            claims = self.repository.acquire_version_uses(
                (first, second), kind=SavedOdooVersionUseKind.COMPARISON, actor=actor, read_holder=holder,
            )
            with self.assertRaises(MigrationConflictError):
                self.repository.release_version_uses((claims[0],), actor=actor)
            evidence, released, _ = self.repository.get_read_use(*identity, 1, claims[0].use_id)
            self.assertIsNone(released)
            self.assertEqual(set(evidence.claims), set(claims))
            with self.database.connect(self.database.registry_path) as connection:
                connection.execute("UPDATE saved_odoo_read_holder SET batch_hash = ? WHERE use_id = ?", [content_hash("tampered"), claims[1].use_id])
            with self.assertRaises(MigrationConflictError):
                self.repository.release_version_uses(claims, actor=actor)
            with self.database.connect(self.database.registry_path) as connection:
                self.assertEqual(connection.execute(
                    "SELECT count(*) FROM saved_odoo_version_use WHERE released_at IS NOT NULL",
                ).fetchone(), (0,))
                connection.execute("UPDATE saved_odoo_read_holder SET batch_hash = ? WHERE use_id = ?", [evidence.batch_hash, claims[1].use_id])
            with count_duckdb_statements() as statements:
                self.repository.release_version_uses(claims, actor=actor)
            self.assertEqual(sum("UPDATE saved_odoo_version_use" in query for query in statements), 2)
            self.assertFalse(any("SELECT u.use_id" in query for query in statements))
            older = self.repository.get_read_use(*identity, 1, claims[0].use_id)
            newer = self.repository.get_read_use(*identity, 2, claims[1].use_id)
            self.assertIsNotNone(older[1])
            self.assertEqual(older[1], newer[1])


class SavedOdooRegistryUpgradeTests(unittest.TestCase):
    def test_recognized_registry_v1_upgrades_without_changing_existing_data(
        self,
    ) -> None:
        with duckdb.connect(":memory:") as connection:
            ensure_migration_registry_schema(connection, Path("registry.duckdb"))
            for table in SAVED_TABLES:
                connection.execute(f"DROP TABLE {table}")
            connection.execute("UPDATE schema_version SET version = 1")
            ensure_migration_registry_schema(connection, Path("registry.duckdb"))
            self.assertEqual(
                connection.execute("SELECT version FROM schema_version").fetchone(),
                (MIGRATION_REGISTRY_VERSION,),
            )
            self.assertEqual(
                connection.execute(
                    "SELECT from_version, to_version, migration_id FROM schema_migration"
                ).fetchall(),
                [
                    (1, 2, "saved-odoo-data-and-restore-v2"),
                    (2, 3, "saved-odoo-restore-profile-v3"),
                    (3, 4, "saved-odoo-capture-recovery-v4"),
                    (4, 5, "odoo-database-generation-authority-v5"),
                    (5, 6, "saved-odoo-version-retirement-v6"),
                    (6, 7, "company-transfer-group-draft-v7"),
                    (7, 8, "company-group-child-draft-v8"),
                    (8, 9, "saved-odoo-version-use-v9"),
                    (9, 10, "saved-odoo-cleanup-plan-v10"),
                    (10, 11, "saved-odoo-archive-holder-v11"),
                    (11, 12, "saved-odoo-read-holder-batch-v12"),
                ],
            )
            self.assertEqual(
                {str(row[0]) for row in connection.execute("SHOW TABLES").fetchall()},
                set(EXPECTED_REGISTRY_COLUMNS),
            )

    def test_corrupt_baseline_rolls_back_added_tables_and_version(self) -> None:
        with duckdb.connect(":memory:") as connection:
            ensure_migration_registry_schema(connection, Path("registry.duckdb"))
            for table in SAVED_TABLES:
                connection.execute(f"DROP TABLE {table}")
            connection.execute("UPDATE schema_version SET version = 1")
            connection.execute(
                "ALTER TABLE production_run_values ADD COLUMN unexpected VARCHAR"
            )
            with self.assertRaises(MigrationStorageCompatibilityError):
                ensure_migration_registry_schema(connection, Path("registry.duckdb"))
            self.assertEqual(
                connection.execute("SELECT version FROM schema_version").fetchone(),
                (1,),
            )
            self.assertFalse(
                set(SAVED_TABLES)
                & {str(row[0]) for row in connection.execute("SHOW TABLES").fetchall()}
            )
            self.assertEqual(
                connection.execute("SELECT * FROM schema_migration").fetchall(), []
            )


if __name__ == "__main__":
    unittest.main()
