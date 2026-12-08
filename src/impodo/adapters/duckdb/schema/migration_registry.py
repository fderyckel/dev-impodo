"""Create and validate the exact clean-root Migration Project registry."""

from __future__ import annotations

from pathlib import Path

import duckdb

from impodo.domain.project.foundation import MigrationStorageCompatibilityError

from .forward_upgrades import (
    SCHEMA_MIGRATION_COLUMNS,
    ForwardSchemaUpgrade,
    create_schema_migration_ledger,
    ensure_current_schema,
)
from .structure import read_table_columns

MIGRATION_REGISTRY_GENERATION = "impodo-migration-registry-2026-10-31-project-root"
MIGRATION_REGISTRY_BASELINE_VERSION = 1
MIGRATION_REGISTRY_VERSION = 12


EXPECTED_REGISTRY_COLUMNS = {
    "saved_odoo_read_holder": (
        "use_id", "holder_id", "claim_hash", "holder_json", "holder_hash",
        "recovery_json", "recovery_hash", "batch_hash",
    ),
    "saved_odoo_cleanup_plan": (
        "operation_id", "project_id", "saved_data_id", "version_number",
        "data_version_id", "plan_json", "content_hash",
    ),
    "saved_odoo_version_use": (
        "use_id", "project_id", "saved_data_id", "version_number", "data_version_id",
        "claim_json", "content_hash", "released_at",
    ),
    "company_group_child_provision": (
        "group_id", "draft_revision", "operation_id", "request_hash",
        "receipt_json", "receipt_hash", "state",
    ),
    "company_group_child_context": (
        "group_id", "draft_revision", "source_context_hash", "destination_context_hash",
        "migration_run_id", "workspace_id", "projection_hash",
    ),
    "company_transfer_group_identity": ("group_id", "project_id"),
    "company_transfer_group": (
        "group_id", "project_id", "data_version_id", "source_workspace_id",
        "destination_workspace_id", "state", "revision", "revision_hash",
        "created_at", "updated_at",
    ),
    "company_transfer_group_revision": (
        "group_id", "revision", "project_id", "data_version_id",
        "operation_id", "revision_json", "content_hash",
    ),
    "saved_odoo_version_retirement": (
        "project_id", "saved_data_id", "version_number", "data_version_id",
        "operation_id", "retirement_json", "content_hash",
    ),
    "odoo_database_generation": (
        "organization_id", "scope_hash", "generation", "operation_id", "generation_json", "content_hash",
    ),
    "odoo_database_generation_current": (
        "organization_id", "scope_hash", "generation", "generation_hash",
    ),
    "odoo_workspace_database_binding": (
        "workspace_id", "project_id", "organization_id", "role", "scope_hash",
        "generation_hash", "operation_id", "binding_json", "content_hash",
    ),
    "saved_odoo_source_binding": (
        "saved_data_id", "configuration_revision", "source_binding_hash",
    ),
    "saved_odoo_capture_operation": (
        "operation_id", "project_id", "saved_data_id", "expected_revision",
        "configuration_revision", "workspace_id", "data_version_id",
        "operation_json", "content_hash",
    ),
    "saved_odoo_data_identity": ("saved_data_id", "project_id"),
    "saved_odoo_data_definition": (
        "saved_data_id", "project_id", "revision", "configuration_revision",
        "latest_version", "definition_json", "content_hash",
    ),
    "saved_odoo_data_configuration": (
        "saved_data_id", "configuration_revision", "definition_json", "content_hash",
    ),
    "saved_odoo_data_version": (
        "saved_data_id", "project_id", "version_number", "configuration_revision",
        "workspace_id", "data_version_id", "operation_id", "version_json", "content_hash",
    ),
    "saved_odoo_restore_binding": (
        "workspace_id", "project_id", "saved_data_id", "version_number",
        "source_workspace_id", "data_version_id", "generation_id", "binding_json",
        "content_hash",
    ),
    "saved_odoo_restore_profile": (
        "profile_id", "project_id", "saved_data_id", "revision",
        "credential_workspace_id", "profile_json", "content_hash",
    ),
    "production_run_values": ("migration_run_id", "revision", "values_json", "content_hash"),
    "schema_version": (
        "singleton_id",
        "generation",
        "version",
    ),
    "schema_migration": SCHEMA_MIGRATION_COLUMNS,
    "migration_project_identity": ("project_id",),
    "migration_project": (
        "project_id",
        "display_name",
        "migration_purpose",
        "source_system_identity",
        "data_classification",
        "retention_days",
        "status",
        "optimistic_revision",
        "created_at",
        "updated_at",
        "closed_at",
        "archived_at",
    ),
    "data_version_identity": ("data_version_id",),
    "data_version": (
        "data_version_id",
        "project_id",
        "version_number",
        "parent_data_version_id",
        "purpose",
        "state",
        "label",
        "export_as_of",
        "source_package_hash",
        "optimistic_revision",
        "created_at",
        "updated_at",
        "frozen_at",
    ),
    "migration_run_identity": ("migration_run_id",),
    "migration_run": (
        "migration_run_id",
        "project_id",
        "data_version_id",
        "run_number",
        "purpose",
        "label",
        "state",
        "target_binding_id",
        "cutover_selection_id",
        "optimistic_revision",
        "created_at",
        "updated_at",
        "closed_at",
    ),
    "migration_run_target_setup": (
        "migration_run_id",
        "project_id",
        "revision",
        "connection_mode",
        "base_url",
        "database",
        "intended_applications_json",
        "updated_at",
        "company_binding_hash",
        "company_workspace_id",
    ),
    "migration_workspace_identity": ("workspace_id",),
    "migration_workspace": (
        "workspace_id",
        "project_id",
        "data_version_id",
        "migration_run_id",
        "recipe_application_id",
        "display_name",
        "state",
        "setup_state",
        "optimistic_revision",
        "created_at",
        "updated_at",
        "setup_completed_at",
        "closed_at",
    ),
    "target_binding": (
        "target_binding_id",
        "project_id",
        "migration_run_id",
        "environment",
        "connection_target_hash",
        "credential_role",
        "credential_generation",
        "principal_hash",
        "permission_hash",
        "context_hash",
        "schema_dependency_hash",
        "reference_snapshot_hashes_json",
        "content_hash",
        "created_at",
    ),
    "migration_run_requirement_plan": (
        "migration_run_id",
        "project_id",
        "data_version_id",
        "target_binding_id",
        "contract_version",
        "selected_revisions_json",
        "dependencies_json",
        "model_requirements_json",
        "reference_requirements_json",
        "application_order_json",
        "content_hash",
        "created_at",
    ),
    "migration_run_target_schema": (
        "migration_run_id",
        "target_binding_id",
        "requirement_plan_hash",
        "schema_hash",
        "schema_json",
        "captured_at",
    ),
    "migration_run_reference_bundle": (
        "migration_run_id",
        "target_binding_id",
        "bundle_hash",
        "bundle_json",
    ),
    "migration_run_cutover_plan": (
        "migration_run_id",
        "cutover_plan_id",
        "cutover_plan_revision",
        "plan_content_hash",
        "bound_at",
    ),
    "recipe_identity": ("recipe_id",),
    "recipe": (
        "recipe_id",
        "project_id",
        "display_name",
        "business_purpose",
        "current_recipe_revision",
        "optimistic_revision",
        "created_at",
        "updated_at",
        "archived_at",
    ),
    "recipe_revision": (
        "recipe_id",
        "version",
        "parent_version",
        "semantic_hash",
        "payload_hash",
        "storage_key",
        "artifact_hash",
        "contract_versions_json",
        "provenance_json",
        "published_at",
    ),
    "recipe_application_identity": ("application_id",),
    "recipe_application": (
        "application_id",
        "project_id",
        "migration_run_id",
        "data_version_id",
        "workspace_id",
        "recipe_id",
        "recipe_revision",
        "recipe_semantic_hash",
        "target_binding_id",
        "physical_binding_hash",
        "parameter_values_hash",
        "status",
        "issue_hash",
        "mapping_id",
        "mapping_content_hash",
        "evidence_hash",
        "created_at",
        "updated_at",
    ),
    "recipe_application_issue": (
        "application_id",
        "ordinal",
        "code",
        "level",
        "message",
        "recovery_action",
        "recipe_ids_json",
        "content_hash",
    ),
    "recipe_application_requirement": (
        "application_id",
        "model",
        "fields_json",
        "content_hash",
    ),
    "recipe_application_reference_requirement": (
        "application_id",
        "name",
        "reference_hash",
        "content_hash",
    ),
    "recipe_qualification": (
        "qualification_id",
        "project_id",
        "recipe_id",
        "recipe_revision",
        "application_id",
        "test_target_binding_hash",
        "status",
        "expected_outcomes_json",
        "evidence_storage_key",
        "artifact_hash",
        "evidence_hash",
        "qualified_by_issuer",
        "qualified_by_subject",
        "qualified_by_display_name",
        "qualified_at",
    ),
    "cutover_plan_identity": ("cutover_plan_id",),
    "cutover_plan": (
        "cutover_plan_id",
        "project_id",
        "display_name",
        "current_revision",
        "optimistic_revision",
        "created_at",
        "updated_at",
        "archived_at",
    ),
    "cutover_plan_revision": (
        "cutover_plan_id",
        "version",
        "parent_version",
        "shared_controls_json",
        "requirement_plan_hash",
        "meaning_hash",
        "content_hash",
        "created_by_issuer",
        "created_by_subject",
        "created_by_display_name",
        "created_at",
    ),
    "cutover_plan_recipe": (
        "cutover_plan_id",
        "plan_revision",
        "recipe_id",
        "recipe_revision",
        "semantic_hash",
    ),
    "cutover_dependency": (
        "cutover_plan_id",
        "plan_revision",
        "before_recipe_id",
        "after_recipe_id",
        "kind",
        "reason",
    ),
    "cutover_write_ownership": (
        "cutover_plan_id",
        "plan_revision",
        "recipe_id",
        "model",
        "field",
    ),
    "cutover_plan_qualification": (
        "qualification_id",
        "project_id",
        "cutover_plan_id",
        "cutover_plan_revision",
        "plan_content_hash",
        "test_run_id",
        "application_ids_json",
        "application_qualification_ids_json",
        "target_binding_hash",
        "requirement_plan_hash",
        "integrated_evidence_hash",
        "evidence_storage_key",
        "artifact_hash",
        "status",
        "qualified_by_issuer",
        "qualified_by_subject",
        "qualified_by_display_name",
        "qualified_at",
    ),
    "project_cutover_selection": (
        "cutover_selection_id",
        "project_id",
        "cutover_plan_id",
        "cutover_plan_revision",
        "qualification_id",
        "content_hash",
        "selected_by_issuer",
        "selected_by_subject",
        "selected_by_display_name",
        "selected_at",
    ),
    "test_run_setup_binding": (
        "test_run_setup_id",
        "project_id",
        "migration_run_id",
        "data_version_id",
        "setup_workspace_id",
        "selected_revisions_json",
        "dependencies_json",
        "state",
        "target_binding_id",
        "content_hash",
        "created_at",
        "activated_at",
        "contract_version",
    ),
    "test_run_parameter_values": (
        "test_run_setup_id",
        "project_id",
        "migration_run_id",
        "revision",
        "values_json",
        "content_hash",
        "updated_by_issuer",
        "updated_by_subject",
        "updated_by_display_name",
        "updated_at",
        "contract_version",
    ),
    "production_run_binding": (
        "production_run_binding_id",
        "project_id",
        "migration_run_id",
        "data_version_id",
        "setup_workspace_id",
        "cutover_selection_id",
        "qualification_id",
        "cutover_plan_id",
        "cutover_plan_revision",
        "plan_content_hash",
        "test_target_binding_hash",
        "state",
        "target_binding_id",
        "read_credential_generation",
        "write_credential_generation",
        "write_principal_hash",
        "write_permission_hash",
        "write_context_hash",
        "parameter_values_hash",
        "control_values_hash",
        "activation_evidence_hash",
        "content_hash",
        "created_at",
        "activated_at",
        "contract_version",
    ),
    "correction_run_binding": (
        "correction_binding_id",
        "project_id",
        "data_version_id",
        "completed_migration_run_id",
        "completed_workspace_id",
        "origin_manifest_id",
        "origin_manifest_hash",
        "origin_storage_key",
        "origin_artifact_hash",
        "target_index_id",
        "target_index_hash",
        "target_index_storage_key",
        "target_index_artifact_hash",
        "successor_migration_run_id",
        "successor_workspace_id",
        "current_mapping_hash",
        "current_prepared_hash",
        "current_plan_id",
        "current_plan_hash",
        "current_plan_storage_key",
        "current_plan_artifact_hash",
        "current_confirmation_id",
        "current_confirmation_hash",
        "current_confirmation_storage_key",
        "current_confirmation_artifact_hash",
        "optimistic_revision",
        "created_at",
        "updated_at",
        "contract_version",
    ),
    "project_operation_intent": (
        "operation_id",
        "project_id",
        "owner_kind",
        "owner_id",
        "kind",
        "request_hash",
        "expected_revision",
        "state",
        "stage",
        "detail_json",
        "result_json",
        "last_error",
        "actor_issuer",
        "actor_subject",
        "actor_display_name",
        "created_at",
        "updated_at",
    ),
    "migration_event": (
        "event_id",
        "project_id",
        "aggregate_kind",
        "aggregate_id",
        "aggregate_revision",
        "event_type",
        "detail_json",
        "actor_issuer",
        "actor_subject",
        "actor_display_name",
        "occurred_at",
    ),
}


def ensure_migration_registry_schema(
    connection: duckdb.DuckDBPyConnection,
    database_path: Path,
) -> None:
    """Create, upgrade, and exactly validate the current registry schema."""

    tables = _tables(connection)
    if not tables:
        _initialize_migration_registry(connection)
        return
    try:
        ensure_current_schema(
            connection,
            expected_generation=MIGRATION_REGISTRY_GENERATION,
            baseline_version=MIGRATION_REGISTRY_BASELINE_VERSION,
            target_version=MIGRATION_REGISTRY_VERSION,
            upgrades=MIGRATION_REGISTRY_UPGRADES,
            validate_current=lambda: _validate_current_registry_schema(
                connection,
                database_path,
            ),
            compatibility_error=lambda: _compatibility_error(database_path),
        )
    except MigrationStorageCompatibilityError:
        raise
    except duckdb.Error as error:
        raise _compatibility_error(database_path) from error


def _validate_current_registry_schema(
    connection: duckdb.DuckDBPyConnection,
    database_path: Path,
) -> None:
    if set(_tables(connection)) != set(EXPECTED_REGISTRY_COLUMNS):
        raise _compatibility_error(database_path)
    columns = read_table_columns(connection)
    for table, expected in EXPECTED_REGISTRY_COLUMNS.items():
        if columns.get(table, ()) != expected:
            raise _compatibility_error(database_path)


def _create_test_run_parameter_values(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    connection.execute(
        """
        CREATE TABLE test_run_parameter_values (
            test_run_setup_id VARCHAR PRIMARY KEY,
            project_id VARCHAR NOT NULL REFERENCES
                migration_project_identity(project_id),
            migration_run_id VARCHAR NOT NULL UNIQUE REFERENCES
                migration_run_identity(migration_run_id),
            revision INTEGER NOT NULL CHECK (revision >= 1),
            values_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            updated_by_issuer VARCHAR NOT NULL,
            updated_by_subject VARCHAR NOT NULL,
            updated_by_display_name VARCHAR NOT NULL,
            updated_at VARCHAR NOT NULL,
            contract_version INTEGER NOT NULL CHECK (contract_version IN (1, 2))
        )
        """
    )


def _create_correction_run_binding(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    connection.execute(
        """
        CREATE TABLE correction_run_binding (
            correction_binding_id VARCHAR PRIMARY KEY,
            project_id VARCHAR NOT NULL REFERENCES
                migration_project_identity(project_id),
            data_version_id VARCHAR NOT NULL REFERENCES
                data_version_identity(data_version_id),
            completed_migration_run_id VARCHAR NOT NULL UNIQUE REFERENCES
                migration_run_identity(migration_run_id),
            completed_workspace_id VARCHAR NOT NULL UNIQUE REFERENCES
                migration_workspace_identity(workspace_id),
            origin_manifest_id VARCHAR NOT NULL UNIQUE,
            origin_manifest_hash VARCHAR NOT NULL,
            origin_storage_key VARCHAR NOT NULL,
            origin_artifact_hash VARCHAR NOT NULL,
            target_index_id VARCHAR NOT NULL UNIQUE,
            target_index_hash VARCHAR NOT NULL,
            target_index_storage_key VARCHAR NOT NULL,
            target_index_artifact_hash VARCHAR NOT NULL,
            successor_migration_run_id VARCHAR UNIQUE REFERENCES
                migration_run_identity(migration_run_id),
            successor_workspace_id VARCHAR UNIQUE REFERENCES
                migration_workspace_identity(workspace_id),
            current_mapping_hash VARCHAR,
            current_prepared_hash VARCHAR,
            current_plan_id VARCHAR UNIQUE,
            current_plan_hash VARCHAR,
            current_plan_storage_key VARCHAR,
            current_plan_artifact_hash VARCHAR,
            current_confirmation_id VARCHAR UNIQUE,
            current_confirmation_hash VARCHAR,
            current_confirmation_storage_key VARCHAR,
            current_confirmation_artifact_hash VARCHAR,
            optimistic_revision INTEGER NOT NULL CHECK (
                optimistic_revision >= 1
            ),
            created_at VARCHAR NOT NULL,
            updated_at VARCHAR NOT NULL,
            contract_version INTEGER NOT NULL CHECK (contract_version = 1),
            CHECK (
                (successor_migration_run_id IS NULL AND successor_workspace_id IS NULL)
                OR
                (successor_migration_run_id IS NOT NULL AND successor_workspace_id IS NOT NULL)
            ),
            CHECK (
                (current_plan_id IS NULL AND current_plan_hash IS NULL
                    AND current_plan_storage_key IS NULL
                    AND current_plan_artifact_hash IS NULL)
                OR
                (current_plan_id IS NOT NULL AND current_plan_hash IS NOT NULL
                    AND current_plan_storage_key IS NOT NULL
                    AND current_plan_artifact_hash IS NOT NULL
                    AND current_mapping_hash IS NOT NULL
                    AND current_prepared_hash IS NOT NULL)
            ),
            CHECK (
                (current_confirmation_id IS NULL
                    AND current_confirmation_hash IS NULL
                    AND current_confirmation_storage_key IS NULL
                    AND current_confirmation_artifact_hash IS NULL)
                OR
                (current_confirmation_id IS NOT NULL
                    AND current_confirmation_hash IS NOT NULL
                    AND current_confirmation_storage_key IS NOT NULL
                    AND current_confirmation_artifact_hash IS NOT NULL
                    AND current_plan_id IS NOT NULL)
            )
        )
        """
    )


def _create_production_run_values(connection: duckdb.DuckDBPyConnection) -> None:
    connection.execute("""
        CREATE TABLE production_run_values (
            migration_run_id VARCHAR PRIMARY KEY REFERENCES migration_run_identity(migration_run_id),
            revision INTEGER NOT NULL CHECK (revision >= 1),
            values_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL
        )
    """)


def _create_saved_odoo_data(connection: duckdb.DuckDBPyConnection) -> None:
    """Add retained capture definitions and immutable source references."""

    connection.execute(
        """
        CREATE TABLE saved_odoo_data_identity (
            saved_data_id VARCHAR PRIMARY KEY,
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id)
        );
        CREATE TABLE saved_odoo_data_definition (
            saved_data_id VARCHAR PRIMARY KEY REFERENCES saved_odoo_data_identity(saved_data_id),
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            revision INTEGER NOT NULL CHECK (revision >= 1),
            configuration_revision INTEGER NOT NULL CHECK (configuration_revision >= 1),
            latest_version INTEGER CHECK (latest_version >= 1),
            definition_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL
        );
        CREATE TABLE saved_odoo_data_configuration (
            saved_data_id VARCHAR NOT NULL REFERENCES saved_odoo_data_identity(saved_data_id),
            configuration_revision INTEGER NOT NULL CHECK (configuration_revision >= 1),
            definition_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            PRIMARY KEY (saved_data_id, configuration_revision)
        );
        CREATE TABLE saved_odoo_data_version (
            saved_data_id VARCHAR NOT NULL REFERENCES saved_odoo_data_identity(saved_data_id),
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            version_number INTEGER NOT NULL CHECK (version_number >= 1),
            configuration_revision INTEGER NOT NULL CHECK (configuration_revision >= 1),
            workspace_id VARCHAR NOT NULL REFERENCES migration_workspace_identity(workspace_id),
            data_version_id VARCHAR NOT NULL REFERENCES data_version_identity(data_version_id),
            operation_id VARCHAR NOT NULL UNIQUE,
            version_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            PRIMARY KEY (saved_data_id, version_number),
            FOREIGN KEY (saved_data_id, configuration_revision) REFERENCES
                saved_odoo_data_configuration(saved_data_id, configuration_revision)
        );
        CREATE TABLE saved_odoo_restore_binding (
            workspace_id VARCHAR PRIMARY KEY REFERENCES migration_workspace_identity(workspace_id),
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            saved_data_id VARCHAR NOT NULL,
            version_number INTEGER NOT NULL,
            source_workspace_id VARCHAR NOT NULL REFERENCES migration_workspace_identity(workspace_id),
            data_version_id VARCHAR NOT NULL REFERENCES data_version_identity(data_version_id),
            generation_id VARCHAR NOT NULL UNIQUE,
            binding_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            FOREIGN KEY (saved_data_id, version_number) REFERENCES
                saved_odoo_data_version(saved_data_id, version_number)
        )
        """
    )
    _create_saved_odoo_restore_profile(connection)


def _create_saved_odoo_restore_profile(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    """Create the optional remembered destination choices for saved data."""

    connection.execute(
        """
        CREATE TABLE saved_odoo_restore_profile (
            profile_id VARCHAR PRIMARY KEY,
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            saved_data_id VARCHAR NOT NULL REFERENCES saved_odoo_data_identity(saved_data_id),
            revision INTEGER NOT NULL CHECK (revision >= 1),
            credential_workspace_id VARCHAR REFERENCES migration_workspace_identity(workspace_id),
            profile_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL
        )
        """
    )


def _upgrade_saved_odoo_restore_profile(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    """Accept v2 with or without profiles, then require the exact v3 layout.

    Early v2 registries predate restore profiles. Later v2 registries already
    contain this table and may have saved choices. The shared upgrade runner
    validates every table before committing either variant; any other layout
    difference rolls back the table, version, and ledger together.
    """

    if "saved_odoo_restore_profile" not in _tables(connection):
        _create_saved_odoo_restore_profile(connection)


def _create_saved_odoo_capture_operation(connection: duckdb.DuckDBPyConnection) -> None:
    """Keep refresh ownership durable before capture and acceptance publish."""

    connection.execute(
        """
        CREATE TABLE saved_odoo_capture_operation (
            operation_id VARCHAR PRIMARY KEY,
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            saved_data_id VARCHAR NOT NULL REFERENCES saved_odoo_data_identity(saved_data_id),
            expected_revision INTEGER NOT NULL CHECK (expected_revision >= 1),
            configuration_revision INTEGER NOT NULL CHECK (configuration_revision >= 1),
            workspace_id VARCHAR NOT NULL REFERENCES migration_workspace_identity(workspace_id),
            data_version_id VARCHAR NOT NULL REFERENCES data_version_identity(data_version_id),
            operation_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            FOREIGN KEY (saved_data_id, configuration_revision) REFERENCES
                saved_odoo_data_configuration(saved_data_id, configuration_revision)
        )
        """
    )


def _create_odoo_database_bindings(connection: duckdb.DuckDBPyConnection) -> None:
    """Add explicit Organization database generations without admitting old workspaces."""

    connection.execute("""
        CREATE TABLE odoo_database_generation (
            organization_id VARCHAR NOT NULL,
            scope_hash VARCHAR NOT NULL,
            generation BIGINT NOT NULL CHECK (generation >= 0),
            operation_id VARCHAR,
            generation_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            PRIMARY KEY (organization_id, scope_hash, generation),
            UNIQUE (organization_id, operation_id)
        );
        CREATE TABLE odoo_database_generation_current (
            organization_id VARCHAR NOT NULL,
            scope_hash VARCHAR NOT NULL,
            generation BIGINT NOT NULL CHECK (generation >= 0),
            generation_hash VARCHAR NOT NULL,
            PRIMARY KEY (organization_id, scope_hash)
        );
        CREATE TABLE odoo_workspace_database_binding (
            workspace_id VARCHAR NOT NULL REFERENCES migration_workspace_identity(workspace_id),
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            organization_id VARCHAR NOT NULL,
            role VARCHAR NOT NULL CHECK (role IN ('SOURCE', 'DESTINATION')),
            scope_hash VARCHAR NOT NULL,
            generation_hash VARCHAR NOT NULL,
            operation_id VARCHAR NOT NULL,
            binding_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            PRIMARY KEY (workspace_id, role, scope_hash)
        );
        CREATE TABLE saved_odoo_source_binding (
            saved_data_id VARCHAR NOT NULL,
            configuration_revision INTEGER NOT NULL,
            source_binding_hash VARCHAR NOT NULL,
            PRIMARY KEY (saved_data_id, configuration_revision),
            FOREIGN KEY (saved_data_id, configuration_revision) REFERENCES
                saved_odoo_data_configuration(saved_data_id, configuration_revision)
        )
    """)


def _create_saved_odoo_version_retirement(connection: duckdb.DuckDBPyConnection) -> None:
    """Fence retired versions without deleting source evidence or recycling IDs."""

    connection.execute("""
        CREATE TABLE saved_odoo_version_retirement (
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            saved_data_id VARCHAR NOT NULL,
            version_number INTEGER NOT NULL CHECK (version_number >= 1),
            data_version_id VARCHAR NOT NULL UNIQUE REFERENCES data_version_identity(data_version_id),
            operation_id VARCHAR NOT NULL UNIQUE,
            retirement_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            PRIMARY KEY (saved_data_id, version_number),
            FOREIGN KEY (saved_data_id, version_number) REFERENCES
                saved_odoo_data_version(saved_data_id, version_number)
        )
    """)


def _create_company_transfer_group(connection: duckdb.DuckDBPyConnection) -> None:
    """Keep group draft ownership and exact protected revision references durable."""

    connection.execute("""
        CREATE TABLE company_transfer_group_identity (
            group_id VARCHAR PRIMARY KEY,
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id)
        );
        CREATE TABLE company_transfer_group (
            group_id VARCHAR PRIMARY KEY REFERENCES company_transfer_group_identity(group_id),
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            data_version_id VARCHAR NOT NULL REFERENCES data_version_identity(data_version_id),
            source_workspace_id VARCHAR NOT NULL REFERENCES migration_workspace_identity(workspace_id),
            destination_workspace_id VARCHAR NOT NULL REFERENCES migration_workspace_identity(workspace_id),
            state VARCHAR NOT NULL CHECK (state = 'DRAFT'),
            revision INTEGER NOT NULL CHECK (revision >= 1),
            revision_hash VARCHAR NOT NULL,
            created_at VARCHAR NOT NULL,
            updated_at VARCHAR NOT NULL
        );
        CREATE TABLE company_transfer_group_revision (
            group_id VARCHAR NOT NULL REFERENCES company_transfer_group_identity(group_id),
            revision INTEGER NOT NULL CHECK (revision >= 1),
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            data_version_id VARCHAR NOT NULL REFERENCES data_version_identity(data_version_id),
            operation_id VARCHAR NOT NULL UNIQUE,
            revision_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            PRIMARY KEY (group_id, revision)
        )
    """)

def _create_company_group_children(connection: duckdb.DuckDBPyConnection) -> None:
    connection.execute("""
        CREATE TABLE company_group_child_provision (
            group_id VARCHAR NOT NULL REFERENCES company_transfer_group_identity(group_id),
            draft_revision INTEGER NOT NULL CHECK (draft_revision >= 1),
            operation_id VARCHAR NOT NULL UNIQUE,
            request_hash VARCHAR NOT NULL,
            receipt_json VARCHAR NOT NULL,
            receipt_hash VARCHAR NOT NULL,
            state VARCHAR NOT NULL CHECK (state IN ('PENDING', 'COMMITTED')),
            PRIMARY KEY (group_id, draft_revision)
        );
        CREATE TABLE company_group_child_context (
            group_id VARCHAR NOT NULL REFERENCES company_transfer_group_identity(group_id),
            draft_revision INTEGER NOT NULL CHECK (draft_revision >= 1),
            source_context_hash VARCHAR NOT NULL,
            destination_context_hash VARCHAR NOT NULL,
            migration_run_id VARCHAR NOT NULL UNIQUE REFERENCES migration_run_identity(migration_run_id),
            workspace_id VARCHAR NOT NULL UNIQUE REFERENCES migration_workspace_identity(workspace_id),
            projection_hash VARCHAR NOT NULL,
            PRIMARY KEY (group_id, draft_revision, source_context_hash)
        )
    """)


def _create_saved_odoo_version_use(connection: duckdb.DuckDBPyConnection) -> None:
    """Preserve independent protected readers until exact durable release."""
    connection.execute("""
        CREATE TABLE saved_odoo_version_use (
            use_id VARCHAR PRIMARY KEY,
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            saved_data_id VARCHAR NOT NULL,
            version_number INTEGER NOT NULL CHECK (version_number >= 1),
            data_version_id VARCHAR NOT NULL REFERENCES data_version_identity(data_version_id),
            claim_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            released_at VARCHAR,
            FOREIGN KEY (saved_data_id, version_number) REFERENCES
                saved_odoo_data_version(saved_data_id, version_number)
        )
    """)


def _create_saved_odoo_cleanup_plan(connection: duckdb.DuckDBPyConnection) -> None:
    """Keep exact metadata-only assessments; never release or delete evidence."""
    connection.execute("""
        CREATE TABLE saved_odoo_cleanup_plan (
            operation_id VARCHAR PRIMARY KEY,
            project_id VARCHAR NOT NULL REFERENCES migration_project_identity(project_id),
            saved_data_id VARCHAR NOT NULL,
            version_number INTEGER NOT NULL CHECK (version_number >= 1),
            data_version_id VARCHAR NOT NULL REFERENCES data_version_identity(data_version_id),
            plan_json VARCHAR NOT NULL,
            content_hash VARCHAR NOT NULL,
            FOREIGN KEY (saved_data_id, version_number) REFERENCES
                saved_odoo_data_version(saved_data_id, version_number)
        )
    """)


def _create_saved_odoo_archive_holder(connection: duckdb.DuckDBPyConnection) -> None:
    """Add exact new OS-owned archive claims; existing claims remain unproved."""
    connection.execute("""
        CREATE TABLE saved_odoo_archive_holder (
            -- The exact parent claim is verified in the same transaction as
            -- insertion and again at recovery. DuckDB cannot UPDATE the
            -- parent's release marker while a child foreign key refers to it.
            use_id VARCHAR PRIMARY KEY,
            holder_id VARCHAR UNIQUE NOT NULL,
            claim_hash VARCHAR NOT NULL,
            holder_json VARCHAR NOT NULL,
            holder_hash VARCHAR NOT NULL,
            recovery_json VARCHAR,
            recovery_hash VARCHAR,
            CHECK ((recovery_json IS NULL) = (recovery_hash IS NULL))
        )
    """)


def _create_saved_odoo_read_holder(connection: duckdb.DuckDBPyConnection) -> None:
    """Allow one original lock to bind an exact one- or two-claim read group."""
    connection.execute("""
        CREATE TABLE saved_odoo_read_holder (
            use_id VARCHAR PRIMARY KEY,
            holder_id VARCHAR NOT NULL,
            claim_hash VARCHAR NOT NULL,
            holder_json VARCHAR NOT NULL,
            holder_hash VARCHAR NOT NULL,
            recovery_json VARCHAR,
            recovery_hash VARCHAR,
            batch_hash VARCHAR NOT NULL,
            CHECK ((recovery_json IS NULL) = (recovery_hash IS NULL))
        )
    """)


def _upgrade_saved_odoo_read_holder(connection: duckdb.DuckDBPyConnection) -> None:
    """Migrate v11 singleton evidence without changing its review/recovery hashes."""
    _create_saved_odoo_read_holder(connection)
    connection.execute("""
        INSERT INTO saved_odoo_read_holder
        SELECT use_id, holder_id, claim_hash, holder_json, holder_hash,
               recovery_json, recovery_hash,
               'sha256:' || sha256(to_json([[use_id, claim_hash]]))
          FROM saved_odoo_archive_holder
    """)
    connection.execute("DROP TABLE saved_odoo_archive_holder")


MIGRATION_REGISTRY_UPGRADES: dict[int, ForwardSchemaUpgrade] = {
    1: ForwardSchemaUpgrade("saved-odoo-data-and-restore-v2", _create_saved_odoo_data),
    2: ForwardSchemaUpgrade(
        "saved-odoo-restore-profile-v3", _upgrade_saved_odoo_restore_profile
    ),
    3: ForwardSchemaUpgrade("saved-odoo-capture-recovery-v4", _create_saved_odoo_capture_operation),
    4: ForwardSchemaUpgrade("odoo-database-generation-authority-v5", _create_odoo_database_bindings),
    5: ForwardSchemaUpgrade("saved-odoo-version-retirement-v6", _create_saved_odoo_version_retirement),
    6: ForwardSchemaUpgrade("company-transfer-group-draft-v7", _create_company_transfer_group),
    7: ForwardSchemaUpgrade("company-group-child-draft-v8", _create_company_group_children),
    8: ForwardSchemaUpgrade("saved-odoo-version-use-v9", _create_saved_odoo_version_use),
    9: ForwardSchemaUpgrade("saved-odoo-cleanup-plan-v10", _create_saved_odoo_cleanup_plan),
    10: ForwardSchemaUpgrade("saved-odoo-archive-holder-v11", _create_saved_odoo_archive_holder),
    11: ForwardSchemaUpgrade("saved-odoo-read-holder-batch-v12", _upgrade_saved_odoo_read_holder),
}


def _initialize_migration_registry(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    connection.begin()
    try:
        connection.execute(
            f"""
            CREATE TABLE schema_version (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                generation VARCHAR NOT NULL,
                version INTEGER NOT NULL
            );
            INSERT INTO schema_version VALUES (
                1, '{MIGRATION_REGISTRY_GENERATION}', {MIGRATION_REGISTRY_VERSION}
            );

            CREATE TABLE migration_project_identity (
                project_id VARCHAR PRIMARY KEY
            );

            CREATE TABLE migration_project (
                project_id VARCHAR PRIMARY KEY REFERENCES
                    migration_project_identity(project_id),
                display_name VARCHAR NOT NULL,
                migration_purpose VARCHAR NOT NULL,
                source_system_identity VARCHAR NOT NULL,
                data_classification VARCHAR NOT NULL,
                retention_days INTEGER NOT NULL CHECK (
                    retention_days BETWEEN 1 AND 3650
                ),
                status VARCHAR NOT NULL CHECK (
                    status IN ('DRAFT', 'ACTIVE', 'CLOSED', 'ARCHIVED')
                ),
                optimistic_revision INTEGER NOT NULL CHECK (
                    optimistic_revision >= 1
                ),
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                closed_at VARCHAR,
                archived_at VARCHAR
            );

            CREATE TABLE data_version_identity (
                data_version_id VARCHAR PRIMARY KEY
            );

            CREATE TABLE data_version (
                data_version_id VARCHAR PRIMARY KEY REFERENCES
                    data_version_identity(data_version_id),
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                version_number INTEGER NOT NULL CHECK (version_number >= 1),
                parent_data_version_id VARCHAR REFERENCES
                    data_version_identity(data_version_id),
                purpose VARCHAR NOT NULL CHECK (
                    purpose IN ('AUTHORING', 'TEST', 'PRODUCTION')
                ),
                state VARCHAR NOT NULL CHECK (state IN ('DRAFT', 'FROZEN')),
                label VARCHAR NOT NULL,
                export_as_of VARCHAR NOT NULL,
                source_package_hash VARCHAR,
                optimistic_revision INTEGER NOT NULL CHECK (
                    optimistic_revision >= 1
                ),
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                frozen_at VARCHAR,
                UNIQUE (project_id, version_number)
            );

            CREATE TABLE migration_run_identity (
                migration_run_id VARCHAR PRIMARY KEY
            );

            CREATE TABLE migration_run (
                migration_run_id VARCHAR PRIMARY KEY REFERENCES
                    migration_run_identity(migration_run_id),
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                data_version_id VARCHAR NOT NULL REFERENCES
                    data_version_identity(data_version_id),
                run_number INTEGER NOT NULL CHECK (run_number >= 1),
                purpose VARCHAR NOT NULL CHECK (
                    purpose IN ('AUTHORING', 'TEST', 'PRODUCTION')
                ),
                label VARCHAR NOT NULL,
                state VARCHAR NOT NULL CHECK (
                    state IN (
                        'DRAFT', 'READY', 'RUNNING', 'INCOMPLETE',
                        'COMPLETED', 'CLOSED'
                    )
                ),
                target_binding_id VARCHAR,
                cutover_selection_id VARCHAR,
                optimistic_revision INTEGER NOT NULL CHECK (
                    optimistic_revision >= 1
                ),
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                closed_at VARCHAR,
                UNIQUE (project_id, run_number)
            );

            CREATE TABLE migration_workspace_identity (
                workspace_id VARCHAR PRIMARY KEY
            );

            CREATE TABLE migration_run_target_setup (
                migration_run_id VARCHAR PRIMARY KEY REFERENCES
                    migration_run_identity(migration_run_id),
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                revision INTEGER NOT NULL CHECK (revision >= 1),
                connection_mode VARCHAR NOT NULL CHECK (
                    connection_mode IN ('LOCAL', 'REMOTE')
                ),
                base_url VARCHAR NOT NULL,
                database VARCHAR NOT NULL,
                intended_applications_json VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                company_binding_hash VARCHAR NOT NULL DEFAULT '',
                company_workspace_id VARCHAR
            );

            CREATE TABLE migration_workspace (
                workspace_id VARCHAR PRIMARY KEY REFERENCES
                    migration_workspace_identity(workspace_id),
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                data_version_id VARCHAR NOT NULL REFERENCES
                    data_version_identity(data_version_id),
                migration_run_id VARCHAR NOT NULL REFERENCES
                    migration_run_identity(migration_run_id),
                recipe_application_id VARCHAR UNIQUE,
                display_name VARCHAR NOT NULL,
                state VARCHAR NOT NULL CHECK (state IN ('OPEN', 'CLOSED')),
                setup_state VARCHAR NOT NULL CHECK (
                    setup_state IN ('DRAFT', 'READY')
                ),
                optimistic_revision INTEGER NOT NULL CHECK (
                    optimistic_revision >= 1
                ),
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                setup_completed_at VARCHAR,
                closed_at VARCHAR
            );

            CREATE TABLE target_binding (
                target_binding_id VARCHAR PRIMARY KEY,
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                migration_run_id VARCHAR NOT NULL UNIQUE REFERENCES
                    migration_run_identity(migration_run_id),
                environment VARCHAR NOT NULL,
                connection_target_hash VARCHAR NOT NULL,
                credential_role VARCHAR NOT NULL,
                credential_generation VARCHAR NOT NULL,
                principal_hash VARCHAR NOT NULL,
                permission_hash VARCHAR NOT NULL,
                context_hash VARCHAR NOT NULL,
                schema_dependency_hash VARCHAR NOT NULL,
                reference_snapshot_hashes_json VARCHAR NOT NULL,
                content_hash VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL
            );

            CREATE TABLE migration_run_requirement_plan (
                migration_run_id VARCHAR PRIMARY KEY REFERENCES
                    migration_run_identity(migration_run_id),
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                data_version_id VARCHAR NOT NULL REFERENCES
                    data_version_identity(data_version_id),
                target_binding_id VARCHAR NOT NULL REFERENCES
                    target_binding(target_binding_id),
                contract_version INTEGER NOT NULL CHECK (contract_version = 1),
                selected_revisions_json VARCHAR NOT NULL,
                dependencies_json VARCHAR NOT NULL,
                model_requirements_json VARCHAR NOT NULL,
                reference_requirements_json VARCHAR NOT NULL,
                application_order_json VARCHAR NOT NULL,
                content_hash VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL
            );

            CREATE TABLE migration_run_target_schema (
                migration_run_id VARCHAR PRIMARY KEY REFERENCES
                    migration_run_identity(migration_run_id),
                target_binding_id VARCHAR NOT NULL REFERENCES
                    target_binding(target_binding_id),
                requirement_plan_hash VARCHAR NOT NULL,
                schema_hash VARCHAR NOT NULL,
                schema_json VARCHAR NOT NULL,
                captured_at VARCHAR NOT NULL
            );

            CREATE TABLE migration_run_reference_bundle (
                migration_run_id VARCHAR PRIMARY KEY REFERENCES
                    migration_run_identity(migration_run_id),
                target_binding_id VARCHAR NOT NULL REFERENCES
                    target_binding(target_binding_id),
                bundle_hash VARCHAR NOT NULL,
                bundle_json VARCHAR NOT NULL
            );

            CREATE TABLE recipe_identity (
                recipe_id VARCHAR PRIMARY KEY
            );

            CREATE TABLE recipe (
                recipe_id VARCHAR PRIMARY KEY REFERENCES
                    recipe_identity(recipe_id),
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                display_name VARCHAR NOT NULL,
                business_purpose VARCHAR NOT NULL,
                current_recipe_revision INTEGER,
                optimistic_revision INTEGER NOT NULL CHECK (
                    optimistic_revision >= 1
                ),
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                archived_at VARCHAR
            );

            CREATE TABLE recipe_revision (
                recipe_id VARCHAR NOT NULL REFERENCES
                    recipe_identity(recipe_id),
                version INTEGER NOT NULL CHECK (version >= 1),
                parent_version INTEGER,
                semantic_hash VARCHAR NOT NULL,
                payload_hash VARCHAR NOT NULL,
                storage_key VARCHAR NOT NULL,
                artifact_hash VARCHAR NOT NULL,
                contract_versions_json VARCHAR NOT NULL,
                provenance_json VARCHAR NOT NULL,
                published_at VARCHAR NOT NULL,
                PRIMARY KEY (recipe_id, version),
                UNIQUE (recipe_id, semantic_hash)
            );

            CREATE TABLE recipe_application_identity (
                application_id VARCHAR PRIMARY KEY
            );

            CREATE TABLE recipe_application (
                application_id VARCHAR PRIMARY KEY REFERENCES
                    recipe_application_identity(application_id),
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                migration_run_id VARCHAR NOT NULL REFERENCES
                    migration_run_identity(migration_run_id),
                data_version_id VARCHAR NOT NULL REFERENCES
                    data_version_identity(data_version_id),
                workspace_id VARCHAR NOT NULL UNIQUE REFERENCES
                    migration_workspace_identity(workspace_id),
                recipe_id VARCHAR NOT NULL,
                recipe_revision INTEGER NOT NULL,
                recipe_semantic_hash VARCHAR NOT NULL,
                target_binding_id VARCHAR NOT NULL REFERENCES
                    target_binding(target_binding_id),
                physical_binding_hash VARCHAR NOT NULL,
                parameter_values_hash VARCHAR NOT NULL,
                status VARCHAR NOT NULL,
                issue_hash VARCHAR NOT NULL,
                mapping_id VARCHAR,
                mapping_content_hash VARCHAR,
                evidence_hash VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                UNIQUE (migration_run_id, recipe_id),
                FOREIGN KEY (recipe_id, recipe_revision)
                    REFERENCES recipe_revision(recipe_id, version)
            );

            CREATE TABLE recipe_application_issue (
                application_id VARCHAR NOT NULL REFERENCES
                    recipe_application_identity(application_id),
                ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
                code VARCHAR NOT NULL,
                level VARCHAR NOT NULL CHECK (
                    level IN ('BLOCKER', 'REVIEW', 'INFORMATION')
                ),
                message VARCHAR NOT NULL,
                recovery_action VARCHAR NOT NULL,
                recipe_ids_json VARCHAR NOT NULL,
                content_hash VARCHAR NOT NULL,
                PRIMARY KEY (application_id, ordinal)
            );

            CREATE TABLE recipe_application_requirement (
                application_id VARCHAR NOT NULL REFERENCES
                    recipe_application_identity(application_id),
                model VARCHAR NOT NULL,
                fields_json VARCHAR NOT NULL,
                content_hash VARCHAR NOT NULL,
                PRIMARY KEY (application_id, model)
            );

            CREATE TABLE recipe_application_reference_requirement (
                application_id VARCHAR NOT NULL REFERENCES
                    recipe_application_identity(application_id),
                name VARCHAR NOT NULL,
                reference_hash VARCHAR NOT NULL,
                content_hash VARCHAR NOT NULL,
                PRIMARY KEY (application_id, name)
            );

            CREATE TABLE recipe_qualification (
                qualification_id VARCHAR PRIMARY KEY,
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                recipe_id VARCHAR NOT NULL,
                recipe_revision INTEGER NOT NULL,
                application_id VARCHAR NOT NULL UNIQUE REFERENCES
                    recipe_application_identity(application_id),
                test_target_binding_hash VARCHAR NOT NULL,
                status VARCHAR NOT NULL CHECK (status = 'TEST_QUALIFIED'),
                expected_outcomes_json VARCHAR NOT NULL,
                evidence_storage_key VARCHAR NOT NULL,
                artifact_hash VARCHAR NOT NULL,
                evidence_hash VARCHAR NOT NULL,
                qualified_by_issuer VARCHAR NOT NULL,
                qualified_by_subject VARCHAR NOT NULL,
                qualified_by_display_name VARCHAR NOT NULL,
                qualified_at VARCHAR NOT NULL,
                FOREIGN KEY (recipe_id, recipe_revision)
                    REFERENCES recipe_revision(recipe_id, version)
            );

            CREATE TABLE cutover_plan_identity (
                cutover_plan_id VARCHAR PRIMARY KEY
            );

            CREATE TABLE cutover_plan (
                cutover_plan_id VARCHAR PRIMARY KEY REFERENCES
                    cutover_plan_identity(cutover_plan_id),
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                display_name VARCHAR NOT NULL,
                current_revision INTEGER,
                optimistic_revision INTEGER NOT NULL CHECK (
                    optimistic_revision >= 1
                ),
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                archived_at VARCHAR
            );

            CREATE TABLE cutover_plan_revision (
                cutover_plan_id VARCHAR NOT NULL REFERENCES
                    cutover_plan_identity(cutover_plan_id),
                version INTEGER NOT NULL CHECK (version >= 1),
                parent_version INTEGER,
                shared_controls_json VARCHAR NOT NULL,
                requirement_plan_hash VARCHAR NOT NULL,
                meaning_hash VARCHAR NOT NULL,
                content_hash VARCHAR NOT NULL,
                created_by_issuer VARCHAR NOT NULL,
                created_by_subject VARCHAR NOT NULL,
                created_by_display_name VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                PRIMARY KEY (cutover_plan_id, version),
                UNIQUE (cutover_plan_id, meaning_hash)
            );

            CREATE TABLE cutover_plan_recipe (
                cutover_plan_id VARCHAR NOT NULL,
                plan_revision INTEGER NOT NULL,
                recipe_id VARCHAR NOT NULL,
                recipe_revision INTEGER NOT NULL,
                semantic_hash VARCHAR NOT NULL,
                PRIMARY KEY (cutover_plan_id, plan_revision, recipe_id),
                FOREIGN KEY (cutover_plan_id, plan_revision)
                    REFERENCES cutover_plan_revision(cutover_plan_id, version),
                FOREIGN KEY (recipe_id, recipe_revision)
                    REFERENCES recipe_revision(recipe_id, version)
            );

            CREATE TABLE cutover_dependency (
                cutover_plan_id VARCHAR NOT NULL,
                plan_revision INTEGER NOT NULL,
                before_recipe_id VARCHAR NOT NULL REFERENCES
                    recipe_identity(recipe_id),
                after_recipe_id VARCHAR NOT NULL REFERENCES
                    recipe_identity(recipe_id),
                kind VARCHAR NOT NULL,
                reason VARCHAR NOT NULL,
                PRIMARY KEY (
                    cutover_plan_id, plan_revision,
                    before_recipe_id, after_recipe_id
                ),
                FOREIGN KEY (cutover_plan_id, plan_revision)
                    REFERENCES cutover_plan_revision(cutover_plan_id, version)
            );

            CREATE TABLE cutover_write_ownership (
                cutover_plan_id VARCHAR NOT NULL,
                plan_revision INTEGER NOT NULL,
                recipe_id VARCHAR NOT NULL REFERENCES
                    recipe_identity(recipe_id),
                model VARCHAR NOT NULL,
                field VARCHAR NOT NULL,
                PRIMARY KEY (cutover_plan_id, plan_revision, model, field),
                FOREIGN KEY (cutover_plan_id, plan_revision)
                    REFERENCES cutover_plan_revision(cutover_plan_id, version)
            );

            CREATE TABLE migration_run_cutover_plan (
                migration_run_id VARCHAR PRIMARY KEY REFERENCES
                    migration_run_identity(migration_run_id),
                cutover_plan_id VARCHAR NOT NULL,
                cutover_plan_revision INTEGER NOT NULL,
                plan_content_hash VARCHAR NOT NULL,
                bound_at VARCHAR NOT NULL,
                FOREIGN KEY (cutover_plan_id, cutover_plan_revision)
                    REFERENCES cutover_plan_revision(cutover_plan_id, version)
            );

            CREATE TABLE cutover_plan_qualification (
                qualification_id VARCHAR PRIMARY KEY,
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                cutover_plan_id VARCHAR NOT NULL,
                cutover_plan_revision INTEGER NOT NULL,
                plan_content_hash VARCHAR NOT NULL,
                test_run_id VARCHAR NOT NULL REFERENCES
                    migration_run_identity(migration_run_id),
                application_ids_json VARCHAR NOT NULL,
                application_qualification_ids_json VARCHAR NOT NULL,
                target_binding_hash VARCHAR NOT NULL,
                requirement_plan_hash VARCHAR NOT NULL,
                integrated_evidence_hash VARCHAR NOT NULL,
                evidence_storage_key VARCHAR NOT NULL,
                artifact_hash VARCHAR NOT NULL,
                status VARCHAR NOT NULL CHECK (status = 'TEST_QUALIFIED'),
                qualified_by_issuer VARCHAR NOT NULL,
                qualified_by_subject VARCHAR NOT NULL,
                qualified_by_display_name VARCHAR NOT NULL,
                qualified_at VARCHAR NOT NULL,
                FOREIGN KEY (cutover_plan_id, cutover_plan_revision)
                    REFERENCES cutover_plan_revision(cutover_plan_id, version)
            );

            CREATE TABLE project_cutover_selection (
                cutover_selection_id VARCHAR PRIMARY KEY,
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                cutover_plan_id VARCHAR NOT NULL,
                cutover_plan_revision INTEGER NOT NULL,
                qualification_id VARCHAR NOT NULL
                    REFERENCES cutover_plan_qualification(qualification_id),
                content_hash VARCHAR NOT NULL,
                selected_by_issuer VARCHAR NOT NULL,
                selected_by_subject VARCHAR NOT NULL,
                selected_by_display_name VARCHAR NOT NULL,
                selected_at VARCHAR NOT NULL,
                FOREIGN KEY (cutover_plan_id, cutover_plan_revision)
                    REFERENCES cutover_plan_revision(cutover_plan_id, version)
            );

            CREATE TABLE test_run_setup_binding (
                test_run_setup_id VARCHAR PRIMARY KEY,
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                migration_run_id VARCHAR NOT NULL UNIQUE REFERENCES
                    migration_run_identity(migration_run_id),
                data_version_id VARCHAR NOT NULL REFERENCES
                    data_version_identity(data_version_id),
                setup_workspace_id VARCHAR NOT NULL UNIQUE REFERENCES
                    migration_workspace_identity(workspace_id),
                selected_revisions_json VARCHAR NOT NULL,
                dependencies_json VARCHAR NOT NULL,
                state VARCHAR NOT NULL CHECK (state IN ('SETUP', 'ACTIVE')),
                target_binding_id VARCHAR REFERENCES
                    target_binding(target_binding_id),
                content_hash VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                activated_at VARCHAR,
                contract_version INTEGER NOT NULL CHECK (contract_version = 1)
            );

            CREATE TABLE production_run_binding (
                production_run_binding_id VARCHAR PRIMARY KEY,
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                migration_run_id VARCHAR NOT NULL UNIQUE REFERENCES
                    migration_run_identity(migration_run_id),
                data_version_id VARCHAR NOT NULL REFERENCES
                    data_version_identity(data_version_id),
                setup_workspace_id VARCHAR NOT NULL UNIQUE REFERENCES
                    migration_workspace_identity(workspace_id),
                cutover_selection_id VARCHAR NOT NULL REFERENCES
                    project_cutover_selection(cutover_selection_id),
                qualification_id VARCHAR NOT NULL REFERENCES
                    cutover_plan_qualification(qualification_id),
                cutover_plan_id VARCHAR NOT NULL,
                cutover_plan_revision INTEGER NOT NULL,
                plan_content_hash VARCHAR NOT NULL,
                test_target_binding_hash VARCHAR NOT NULL,
                state VARCHAR NOT NULL CHECK (state IN ('SETUP', 'ACTIVE')),
                target_binding_id VARCHAR REFERENCES
                    target_binding(target_binding_id),
                read_credential_generation VARCHAR,
                write_credential_generation VARCHAR,
                write_principal_hash VARCHAR,
                write_permission_hash VARCHAR,
                write_context_hash VARCHAR,
                parameter_values_hash VARCHAR,
                control_values_hash VARCHAR,
                activation_evidence_hash VARCHAR,
                content_hash VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                activated_at VARCHAR,
                contract_version INTEGER NOT NULL CHECK (contract_version = 1),
                FOREIGN KEY (cutover_plan_id, cutover_plan_revision)
                    REFERENCES cutover_plan_revision(cutover_plan_id, version)
            );

            CREATE TABLE project_operation_intent (
                operation_id VARCHAR PRIMARY KEY,
                project_id VARCHAR NOT NULL,
                owner_kind VARCHAR NOT NULL,
                owner_id VARCHAR NOT NULL,
                kind VARCHAR NOT NULL,
                request_hash VARCHAR NOT NULL,
                expected_revision INTEGER,
                state VARCHAR NOT NULL CHECK (
                    state IN ('PENDING', 'COMMITTED', 'FAILED')
                ),
                stage VARCHAR NOT NULL,
                detail_json VARCHAR NOT NULL,
                result_json VARCHAR NOT NULL,
                last_error VARCHAR NOT NULL,
                actor_issuer VARCHAR NOT NULL,
                actor_subject VARCHAR NOT NULL,
                actor_display_name VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            );

            CREATE TABLE migration_event (
                event_id VARCHAR PRIMARY KEY,
                project_id VARCHAR NOT NULL REFERENCES
                    migration_project_identity(project_id),
                aggregate_kind VARCHAR NOT NULL,
                aggregate_id VARCHAR NOT NULL,
                aggregate_revision INTEGER NOT NULL CHECK (
                    aggregate_revision >= 1
                ),
                event_type VARCHAR NOT NULL,
                detail_json VARCHAR NOT NULL,
                actor_issuer VARCHAR NOT NULL,
                actor_subject VARCHAR NOT NULL,
                actor_display_name VARCHAR NOT NULL,
                occurred_at VARCHAR NOT NULL
            );
            """
        )
        _create_test_run_parameter_values(connection)
        _create_production_run_values(connection)
        _create_correction_run_binding(connection)
        _create_saved_odoo_data(connection)
        _create_saved_odoo_capture_operation(connection)
        _create_odoo_database_bindings(connection)
        _create_saved_odoo_version_retirement(connection)
        _create_company_transfer_group(connection)
        _create_company_group_children(connection)
        _create_saved_odoo_version_use(connection)
        _create_saved_odoo_cleanup_plan(connection)
        _create_saved_odoo_read_holder(connection)
        create_schema_migration_ledger(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _tables(connection: duckdb.DuckDBPyConnection) -> tuple[str, ...]:
    return tuple(
        sorted(str(row[0]) for row in connection.execute("SHOW TABLES").fetchall())
    )


def _compatibility_error(database_path: Path) -> MigrationStorageCompatibilityError:
    return MigrationStorageCompatibilityError(str(database_path.resolve()))
