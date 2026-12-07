"""Creation and exact validation of current workspace-engine DuckDB files."""

from __future__ import annotations

import duckdb

from impodo.domain.workspace.workbench import WorkspaceStateCompatibilityError

from ..constants import (
    SCHEMA_BASELINE_VERSION,
    SCHEMA_GENERATION,
    SCHEMA_VERSION,
)
from ..execution_operator_errors import (
    OPERATOR_ERROR_COLUMNS,
    create_operator_error_schema,
)
from ..transfer_navigation import (
    PROGRESS_COLUMNS,
    create_transfer_navigation,
    upgrade_transfer_navigation,
    upgrade_transfer_navigation_versions,
)
from .advanced_coverage import create_advanced_coverage_schema
from .business_intent import BUSINESS_INTENT_COLUMNS, create_business_intent_schema
from .business_intent_assessment import (
    BUSINESS_ASSESSMENT_TABLES,
    create_business_intent_assessment_schema,
)
from .cross_store_coordination import (
    CROSS_STORE_DATA_RECEIPT_COLUMNS,
    WORKSPACE_FENCE_COLUMNS,
    create_cross_store_coordination_schema,
)
from .derived_value_artifact import create_derived_value_artifact_schema
from .execution import create_execution_schema
from .forward_upgrades import (
    SCHEMA_MIGRATION_COLUMNS,
    ForwardSchemaUpgrade,
    create_schema_migration_ledger,
    ensure_current_schema,
)
from .load_control import create_load_control_event_schema, create_load_control_schema
from .odoo_company import create_odoo_company_bindings
from .odoo_saved_source_company import (
    SAVED_SOURCE_COMPANY_COLUMNS,
    create_saved_source_company_schema,
)
from .preflight import create_preflight_schema
from .preparation_session import create_preparation_session_schema
from .prepared_snapshot import create_prepared_snapshot_schema
from .recipe_compilation import (
    create_recipe_compilation_schema,
)
from .reconciliation import create_reconciliation_schema
from .relationship_choice import (
    RELATIONSHIP_CHOICE_COLUMNS,
    create_relationship_choice_schema,
)
from .source_snapshot import create_source_snapshot_schema
from .structure import read_table_columns
from .supporting_lookup import create_supporting_lookup_schema
from .supporting_review import (
    SUPPORTING_REVIEW_COLUMNS,
    SUPPORTING_REVIEW_SUMMARY_COLUMNS,
    create_supporting_review_schema,
    create_supporting_review_summary_schema,
)

_WORKSPACE_PROJECTION_COLUMNS = (
    "singleton_id",
    "name",
    "source_system",
    "source_mode",
    "data_classification",
    "retention_days",
    "odoo_connection_mode",
    "odoo_base_url",
    "odoo_database",
    "intended_applications",
    "intended_models",
    "status",
    "revision",
    "created_at",
    "updated_at",
    "registered_at",
    "mapping_version",
    "current_run_id",
    "approval_status",
    "destination_odoo_connection_mode",
    "destination_odoo_base_url",
    "destination_odoo_database",
    "destination_verified_target_hash",
    "destination_verified_credential_binding_hash",
    "destination_verified_read_principal_hash",
    "destination_verified_odoo_version",
    "destination_verified_at",
    "destination_match_plan_json",
    "transfer_order_plan_json",
    "transfer_review_package_json",
    "transfer_review_approval_json",
    "transfer_preflight_report_json",
)
_AUDIT_EVENT_COLUMNS = (
    "event_id",
    "event_type",
    "workspace_revision",
    "occurred_at",
    "detail",
    "actor_issuer",
    "actor_subject",
    "actor_display_name",
)
_MAPPING_MUTATION_RECEIPT_COLUMNS = (
    "operation_id",
    "action",
    "request_hash",
    "state",
    "submitted_working_draft_version",
    "submitted_mapping_revision_version",
    "working_draft_version",
    "mapping_revision_version",
    "content_identity",
    "failure_code",
    "failure_detail",
    "started_at",
    "completed_at",
    "actor_issuer",
    "actor_subject",
)
_CREATE_MAPPING_VALIDATION_CURRENT = """
    CREATE TABLE mapping_validation_current (
        mapping_id VARCHAR NOT NULL,
        version INTEGER NOT NULL,
        validation_hash VARCHAR NOT NULL,
        operation_id VARCHAR,
        access_hash VARCHAR,
        PRIMARY KEY (mapping_id, version)
    )
"""
_MATCHING_ORDER_PREFERENCE_COLUMNS = (
    "singleton_id",
    "version",
    "source_selection_hash",
    "updated_at",
    "actor_issuer",
    "actor_subject",
    "actor_display_name",
    "preference_json",
)
_MATCHING_ORDER_CHECK_COLUMNS = (
    "check_id",
    "captured_at",
    "source_selection_hash",
    "schema_hash",
    "governance_hash",
    "working_draft_version",
    "working_draft_hash",
    "target_hash",
    "read_credential_binding_hash",
    "read_principal_hash",
    "read_permission_hash",
    "read_context_hash",
    "recommendation_hash",
    "check_json",
)
_MATCHING_ORDER_CHECK_ATTEMPT_COLUMNS = (
    "check_id",
    "status",
    "phase",
    "message",
    "progress_percent",
    "failure_message",
    "created_at",
    "updated_at",
    "finished_at",
)
_MATCHING_ORDER_PROTECTED_IDENTITY_CHOICE_COLUMNS = (
    "check_id",
    "ordinal",
    "dataset_id",
    "target_field",
    "related_model",
    "related_fields_json",
    "key_json",
    "cause",
    "target_match_count",
    "incoming_match_count",
    "group_hash",
    "member_origin",
    "member_position",
    "source_match_count",
)
_ROW_INCLUSION_REVIEW_COLUMNS = (
    "snapshot_hash",
    "identity_hash",
    "physical_selection_hash",
    "source_selection_hash",
    "mapping_content_hash",
    "schema_hash",
    "derived_plan_hash",
    "evaluator_version",
    "checked_at",
    "checked_by",
    "snapshot_json",
)
_ROW_INCLUSION_REVIEW_ROW_COLUMNS = (
    "snapshot_hash",
    "ordinal",
    "dataset_id",
    "dataset_name",
    "source_row",
    "values_json",
    "outcome",
    "rule_sentence",
    "message",
)
_ROW_INCLUSION_CONFIRMATION_COLUMNS = (
    "snapshot_hash",
    "mapping_content_hash",
    "source_selection_hash",
    "confirmed_at",
    "confirmed_by",
)
_ODOO_CAPTURE_SELECTION_CURRENT_COLUMNS = (
    "model",
    "selection_id",
    "version",
)
_ODOO_CAPTURE_MANIFEST_CURRENT_COLUMNS = (
    "dataset_id",
    "manifest_id",
)
_ODOO_RELATIONSHIP_SCOPE_REVISION_COLUMNS = (
    "scope_id",
    "version",
    "content_hash",
    "recorded_at",
    "recorded_by",
    "scope_json",
)
_ODOO_RELATIONSHIP_SCOPE_CURRENT_COLUMNS = (
    "singleton_id",
    "scope_id",
    "version",
)
_NORMALIZATION_RUN_COLUMNS = (
    "run_id",
    "content_hash",
    "staging_run_id",
    "staging_content_hash",
    "quality_run_id",
    "quality_content_hash",
    "mapping_hash",
    "schema_hash",
    "policy_hash",
    "retention_context_hash",
    "eligible_dataset_hash",
    "contract_version",
    "evaluator_version",
    "status",
    "lifecycle_version",
    "published_at",
    "published_by",
    "eligible_record_count",
    "changed_record_count",
    "automatic_group_count",
    "decision_group_count",
    "set_aside_record_count",
    "evaluation_json",
    "dry_run_json",
    "effective_dataset_run_id",
    "effective_dataset_hash",
    "retired_at",
    "retired_reason",
    "successor_run_id",
    "reviewed_group_count",
)
_PREFLIGHT_EXECUTION_PROJECTION_COLUMNS = (
    "run_id",
    "snapshot_hash",
    "snapshot_root_hash",
    "comparison_status",
    "create_count",
    "update_count",
    "unchanged_count",
    "blocked_count",
    "ambiguous_count",
    "relationship_blocker_count",
    "target_hash",
    "target_odoo_version",
    "read_credential_binding_hash",
    "read_principal_hash",
    "read_permission_hash",
    "read_context_hash",
    "execution_shape_ready",
    "contract_version",
    "review_json",
)
_SCHEMA_MIGRATION_COLUMNS = SCHEMA_MIGRATION_COLUMNS
_WORKSPACE_ENGINE_TABLES = frozenset(
    {
        "audit_event", "canonical_prepared_projection", "canonical_staging_current",
        "canonical_staging_row", "canonical_staging_row_issue", "canonical_staging_run",
        "coverage_scope_current", "coverage_scope_revision",
        "cross_store_data_receipt",
        "derived_entity_plan_current", "derived_entity_plan_revision",
        "derived_value_artifact_current", "derived_value_artifact_manifest",
        "effective_dataset_current", "effective_dataset_reconciliation", "effective_row",
        "execution_current", "execution_row", "execution_run", "execution_load_control",
        "execution_rejected_transport", "execution_load_control_event", "execution_operator_error", "mapping_current",
        "mapping_mutation_receipt", "mapping_revision", "mapping_submission", "mapping_validation",
        "mapping_validation_current",
        "matching_order_preference", "matching_order_check",
        "matching_order_check_active", "matching_order_check_attempt",
        "matching_order_check_current", "matching_order_protected_snapshot",
        "matching_order_protected_identity_choice",
        "matching_order_protected_relationship_choice",
        "mapping_row_inclusion_confirmation", "mapping_row_inclusion_current",
        "mapping_row_inclusion_review", "mapping_row_inclusion_review_row",
        "mapping_working_draft", "normalization_current", "normalization_effect",
        "normalization_group", "normalization_run", "normalization_transition",
        "odoo_capture_manifest_current", "odoo_capture_manifest_revision",
        "odoo_capture_selection_current", "odoo_capture_selection_revision",
        "odoo_relationship_scope_current", "odoo_relationship_scope_revision",
        "odoo_model_catalog", "odoo_schema_catalog", "preflight_current",
        "preflight_dataset", "preflight_decision", "preflight_execution_projection",
        "preflight_target_snapshot",
        "preflight_transition", "preparation_direct_identity",
        "preparation_identity_group", "preparation_impact_row", "preparation_lineage",
        "preparation_normalization_finding", "preparation_normalization_group_seed",
        "preparation_physical_row", "preparation_relationship_edge",
        "preparation_session", "preparation_session_derived_artifact",
        "preparation_session_snapshot", "prepared_snapshot_current",
        "prepared_snapshot_manifest", "quality_current", "quality_evidence_projection",
        "quality_cause_member", "quality_issue", "quality_quarantine_entry",
        "quality_row_result",
        "quality_ruleset_current", "quality_ruleset_revision", "quality_run",
        "readiness_run", "recipe_parameter_definitions", "recipe_quality_seed",
        "reconciliation_current", "reconciliation_run", "reference_bundle_current",
        "reference_bundle_revision", "resolution_accounting", "resolution_candidate",
        "resolution_current", "resolution_decision", "resolution_finding",
        "resolution_policy_current", "resolution_policy_revision", "resolution_run",
        "retired_evidence", "schema_governance_current", "schema_governance_revision",
        "schema_migration", "schema_version", "odoo_saved_source_company", "source_accounting_entry",
        "source_accounting_link",
        "source_catalog", "source_configuration", "source_file", "source_selection",
        "source_snapshot_current", "source_snapshot_manifest",
        "supporting_lookup_current", "supporting_lookup_revision",
        "supporting_data_review",
        "supporting_review_projection",
        "business_intent_revision",
        *BUSINESS_ASSESSMENT_TABLES,
        "odoo_company_binding",
        "transformation_impact_row", "transformation_impact_run",
        "transformation_rule_acknowledgement", "transformation_rule_impact",
        "workspace_fence", "workspace_projection_cache", "transfer_navigation",
    }
)


_UNSUPPORTED_WORKSPACE_MESSAGE = (
    "This workspace uses a saved-data generation or version that this Impodo "
    "build cannot safely open. Impodo left its evidence unchanged. Update "
    "Impodo if a newer release created it. Use a compatible release to "
    "reopen this workspace."
)


class WorkspaceEngineSchemaMixin:
    """Create or upgrade the current workspace-engine schema."""

    def _initialize_workspace_database(
        self,
        connection: duckdb.DuckDBPyConnection,
    ) -> None:
        connection.execute(
            f"""
            CREATE TABLE schema_version (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                generation VARCHAR NOT NULL,
                version INTEGER NOT NULL
            );
            INSERT INTO schema_version VALUES (
                1, '{SCHEMA_GENERATION}', {SCHEMA_VERSION}
            );

            CREATE TABLE workspace_projection_cache (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                name VARCHAR NOT NULL,
                source_system VARCHAR NOT NULL,
                source_mode VARCHAR NOT NULL,
                data_classification VARCHAR NOT NULL,
                retention_days INTEGER NOT NULL,
                odoo_connection_mode VARCHAR,
                odoo_base_url VARCHAR NOT NULL,
                odoo_database VARCHAR NOT NULL,
                intended_applications VARCHAR NOT NULL,
                intended_models VARCHAR NOT NULL,
                status VARCHAR NOT NULL,
                revision INTEGER NOT NULL,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                registered_at VARCHAR,
                mapping_version VARCHAR,
                current_run_id VARCHAR,
                approval_status VARCHAR NOT NULL,
                destination_odoo_connection_mode VARCHAR,
                destination_odoo_base_url VARCHAR NOT NULL,
                destination_odoo_database VARCHAR NOT NULL,
                destination_verified_target_hash VARCHAR NOT NULL,
                destination_verified_credential_binding_hash VARCHAR NOT NULL,
                destination_verified_read_principal_hash VARCHAR NOT NULL,
                destination_verified_odoo_version VARCHAR NOT NULL,
                destination_verified_at VARCHAR,
                destination_match_plan_json VARCHAR,
                transfer_order_plan_json VARCHAR,
                transfer_review_package_json VARCHAR,
                transfer_review_approval_json VARCHAR,
                transfer_preflight_report_json VARCHAR
            );

            CREATE TABLE source_file (
                file_id VARCHAR PRIMARY KEY,
                display_name VARCHAR NOT NULL,
                stored_name VARCHAR NOT NULL,
                size_bytes BIGINT NOT NULL,
                sha256 VARCHAR NOT NULL,
                received_at VARCHAR NOT NULL
            );

            CREATE TABLE source_catalog (
                file_id VARCHAR PRIMARY KEY,
                source_sha256 VARCHAR NOT NULL,
                contract_version INTEGER NOT NULL,
                inspected_at VARCHAR NOT NULL,
                catalog_json VARCHAR NOT NULL
            );

            CREATE TABLE source_configuration (
                file_id VARCHAR PRIMARY KEY,
                source_sha256 VARCHAR NOT NULL,
                catalog_hash VARCHAR NOT NULL,
                configuration_json VARCHAR NOT NULL
            );

            CREATE TABLE source_selection (
                singleton_id INTEGER PRIMARY KEY,
                selection_json VARCHAR NOT NULL
            );

            CREATE TABLE odoo_capture_selection_revision (
                selection_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                content_hash VARCHAR NOT NULL UNIQUE,
                model VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                created_by VARCHAR NOT NULL,
                selection_json VARCHAR NOT NULL,
                PRIMARY KEY (selection_id, version)
            );

            CREATE TABLE odoo_capture_selection_current (
                model VARCHAR PRIMARY KEY,
                selection_id VARCHAR NOT NULL,
                version INTEGER NOT NULL
            );

            CREATE TABLE odoo_capture_manifest_revision (
                manifest_id VARCHAR PRIMARY KEY,
                content_hash VARCHAR NOT NULL UNIQUE,
                selection_hash VARCHAR NOT NULL,
                dataset_id VARCHAR NOT NULL,
                row_count BIGINT NOT NULL,
                data_storage_key VARCHAR NOT NULL,
                data_size_bytes BIGINT NOT NULL,
                provenance_size_bytes BIGINT NOT NULL,
                provenance_storage_key VARCHAR NOT NULL UNIQUE,
                retention_until VARCHAR NOT NULL,
                captured_at VARCHAR NOT NULL,
                manifest_json VARCHAR NOT NULL
            );

            CREATE TABLE odoo_capture_manifest_current (
                dataset_id VARCHAR PRIMARY KEY,
                manifest_id VARCHAR NOT NULL
            );

            CREATE TABLE odoo_schema_catalog (
                singleton_id INTEGER PRIMARY KEY,
                catalog_json VARCHAR NOT NULL
            );

            CREATE TABLE odoo_relationship_scope_revision (
                scope_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                content_hash VARCHAR NOT NULL UNIQUE,
                recorded_at VARCHAR NOT NULL,
                recorded_by VARCHAR NOT NULL,
                scope_json VARCHAR NOT NULL,
                PRIMARY KEY (scope_id, version)
            );

            CREATE TABLE odoo_relationship_scope_current (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                scope_id VARCHAR NOT NULL,
                version INTEGER NOT NULL
            );

            CREATE TABLE derived_entity_plan_revision (
                plan_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                source_selection_hash VARCHAR NOT NULL,
                content_hash VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                updated_by VARCHAR NOT NULL,
                plan_json VARCHAR NOT NULL,
                PRIMARY KEY (plan_id, version)
            );

            CREATE TABLE derived_entity_plan_current (
                singleton_id INTEGER PRIMARY KEY,
                plan_id VARCHAR NOT NULL,
                version INTEGER NOT NULL
            );

            CREATE TABLE odoo_model_catalog (
                singleton_id INTEGER PRIMARY KEY,
                catalog_json VARCHAR NOT NULL
            );

            CREATE TABLE mapping_working_draft (
                singleton_id INTEGER PRIMARY KEY,
                mapping_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                source_selection_hash VARCHAR NOT NULL,
                schema_hash VARCHAR NOT NULL,
                content_hash VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                draft_json VARCHAR NOT NULL
            );

            CREATE TABLE mapping_mutation_receipt (
                operation_id VARCHAR PRIMARY KEY,
                action VARCHAR NOT NULL,
                request_hash VARCHAR NOT NULL,
                state VARCHAR NOT NULL,
                submitted_working_draft_version INTEGER,
                submitted_mapping_revision_version INTEGER,
                working_draft_version INTEGER,
                mapping_revision_version INTEGER,
                content_identity VARCHAR NOT NULL,
                failure_code VARCHAR NOT NULL,
                failure_detail VARCHAR NOT NULL,
                started_at VARCHAR NOT NULL,
                completed_at VARCHAR,
                actor_issuer VARCHAR NOT NULL,
                actor_subject VARCHAR NOT NULL
            );

            CREATE TABLE matching_order_preference (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                version INTEGER NOT NULL,
                source_selection_hash VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                actor_issuer VARCHAR NOT NULL,
                actor_subject VARCHAR NOT NULL,
                actor_display_name VARCHAR NOT NULL,
                preference_json VARCHAR NOT NULL
            );

            CREATE TABLE matching_order_check (
                check_id VARCHAR PRIMARY KEY,
                captured_at VARCHAR NOT NULL,
                source_selection_hash VARCHAR NOT NULL,
                schema_hash VARCHAR NOT NULL,
                governance_hash VARCHAR NOT NULL,
                working_draft_version INTEGER NOT NULL,
                working_draft_hash VARCHAR NOT NULL,
                target_hash VARCHAR NOT NULL,
                read_credential_binding_hash VARCHAR NOT NULL,
                read_principal_hash VARCHAR NOT NULL,
                read_permission_hash VARCHAR NOT NULL,
                read_context_hash VARCHAR NOT NULL,
                recommendation_hash VARCHAR NOT NULL,
                check_json VARCHAR NOT NULL
            );

            CREATE TABLE matching_order_check_current (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                check_id VARCHAR NOT NULL
            );

            CREATE TABLE matching_order_check_attempt (
                check_id VARCHAR PRIMARY KEY,
                status VARCHAR NOT NULL,
                phase VARCHAR NOT NULL,
                message VARCHAR NOT NULL,
                progress_percent INTEGER NOT NULL,
                failure_message VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                finished_at VARCHAR
            );

            CREATE TABLE matching_order_check_active (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                check_id VARCHAR NOT NULL
            );

            CREATE TABLE matching_order_protected_snapshot (
                check_id VARCHAR PRIMARY KEY,
                snapshot_hash VARCHAR NOT NULL,
                snapshot_json VARCHAR NOT NULL
            );

            CREATE TABLE matching_order_protected_identity_choice (
                check_id VARCHAR NOT NULL,
                ordinal BIGINT NOT NULL,
                dataset_id VARCHAR NOT NULL,
                target_field VARCHAR NOT NULL,
                related_model VARCHAR NOT NULL,
                related_fields_json VARCHAR NOT NULL,
                key_json VARCHAR NOT NULL,
                cause VARCHAR NOT NULL,
                target_match_count BIGINT NOT NULL,
                incoming_match_count BIGINT NOT NULL,
                group_hash VARCHAR DEFAULT '',
                member_origin VARCHAR DEFAULT '',
                member_position BIGINT DEFAULT 0,
                source_match_count BIGINT DEFAULT 0,
                PRIMARY KEY (check_id, ordinal)
            );
            CREATE INDEX matching_order_protected_identity_choice_lookup
                ON matching_order_protected_identity_choice (
                    check_id, dataset_id, target_field, cause, ordinal
                );
            CREATE INDEX matching_order_protected_identity_group_lookup
                ON matching_order_protected_identity_choice (check_id, group_hash, ordinal);

            CREATE TABLE retired_evidence (
                evidence_type VARCHAR NOT NULL,
                evidence_key VARCHAR NOT NULL,
                retired_at VARCHAR NOT NULL,
                retirement_reason VARCHAR NOT NULL,
                payload_json VARCHAR NOT NULL,
                PRIMARY KEY (evidence_type, evidence_key)
            );

            CREATE TABLE schema_governance_revision (
                governance_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                catalog_hash VARCHAR NOT NULL,
                content_hash VARCHAR NOT NULL,
                governance_json VARCHAR NOT NULL,
                PRIMARY KEY (governance_id, version)
            );

            CREATE TABLE schema_governance_current (
                singleton_id INTEGER PRIMARY KEY,
                governance_id VARCHAR NOT NULL,
                version INTEGER NOT NULL
            );

            CREATE TABLE mapping_revision (
                mapping_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                parent_version INTEGER,
                content_hash VARCHAR NOT NULL,
                source_selection_hash VARCHAR NOT NULL,
                schema_hash VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                revision_json VARCHAR NOT NULL,
                PRIMARY KEY (mapping_id, version)
            );

            CREATE TABLE mapping_current (
                singleton_id INTEGER PRIMARY KEY,
                mapping_id VARCHAR NOT NULL,
                version INTEGER NOT NULL
            );

            CREATE TABLE mapping_validation (
                mapping_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                validator_version VARCHAR NOT NULL,
                validation_hash VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                validation_json VARCHAR NOT NULL,
                PRIMARY KEY (mapping_id, version, validation_hash)
            );
            {_CREATE_MAPPING_VALIDATION_CURRENT};

            CREATE TABLE mapping_submission (
                submission_id VARCHAR PRIMARY KEY,
                mapping_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                content_hash VARCHAR NOT NULL,
                validation_hash VARCHAR NOT NULL,
                submitted_at VARCHAR NOT NULL,
                submission_json VARCHAR NOT NULL
            );

            CREATE TABLE canonical_staging_run (
                run_id VARCHAR PRIMARY KEY,
                content_hash VARCHAR NOT NULL,
                mapping_id VARCHAR NOT NULL,
                mapping_version INTEGER NOT NULL,
                physical_selection_hash VARCHAR NOT NULL,
                source_selection_hash VARCHAR NOT NULL,
                mapping_hash VARCHAR NOT NULL,
                schema_hash VARCHAR NOT NULL,
                derived_plan_hash VARCHAR,
                compiled_plan_hash VARCHAR NOT NULL,
                contract_version INTEGER NOT NULL,
                evaluator_version INTEGER NOT NULL,
                status VARCHAR NOT NULL,
                published_at VARCHAR NOT NULL,
                published_by VARCHAR NOT NULL,
                row_count BIGINT NOT NULL,
                run_issues_json VARCHAR NOT NULL,
                reconciliation_json VARCHAR NOT NULL,
                dataset_reconciliation_json VARCHAR NOT NULL,
                control_totals_json VARCHAR NOT NULL,
                retired_at VARCHAR,
                retired_reason VARCHAR,
                successor_run_id VARCHAR
            );

            CREATE TABLE canonical_staging_row (
                run_id VARCHAR NOT NULL,
                ordinal BIGINT NOT NULL,
                row_id VARCHAR NOT NULL,
                dataset VARCHAR NOT NULL,
                source_row BIGINT NOT NULL,
                target_model VARCHAR NOT NULL,
                disposition VARCHAR NOT NULL,
                record_label VARCHAR NOT NULL DEFAULT '',
                quality_identity_key VARCHAR,
                row_json VARCHAR NOT NULL,
                PRIMARY KEY (run_id, ordinal),
                UNIQUE (run_id, row_id)
            );

            CREATE INDEX canonical_staging_row_lookup
                ON canonical_staging_row (run_id, dataset, disposition);

            CREATE TABLE canonical_staging_current (
                singleton_id INTEGER PRIMARY KEY,
                run_id VARCHAR NOT NULL
            );

            CREATE TABLE quality_ruleset_revision (
                ruleset_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                parent_version INTEGER,
                mapping_hash VARCHAR NOT NULL,
                schema_hash VARCHAR NOT NULL,
                content_hash VARCHAR NOT NULL,
                contract_version INTEGER NOT NULL,
                created_at VARCHAR NOT NULL,
                created_by VARCHAR NOT NULL,
                ruleset_json VARCHAR NOT NULL,
                PRIMARY KEY (ruleset_id, version)
            );

            CREATE TABLE quality_ruleset_current (
                singleton_id INTEGER PRIMARY KEY,
                ruleset_id VARCHAR NOT NULL,
                version INTEGER NOT NULL
            );

            CREATE TABLE quality_run (
                run_id VARCHAR PRIMARY KEY,
                content_hash VARCHAR NOT NULL,
                staging_run_id VARCHAR NOT NULL,
                staging_content_hash VARCHAR NOT NULL,
                ruleset_hash VARCHAR NOT NULL,
                mapping_hash VARCHAR NOT NULL,
                schema_hash VARCHAR NOT NULL,
                retention_context_hash VARCHAR NOT NULL,
                contract_version INTEGER NOT NULL,
                evaluator_version INTEGER NOT NULL,
                status VARCHAR NOT NULL,
                published_at VARCHAR NOT NULL,
                published_by VARCHAR NOT NULL,
                row_count BIGINT NOT NULL,
                source_count BIGINT NOT NULL,
                issue_count BIGINT NOT NULL,
                quarantine_count BIGINT NOT NULL,
                summary_json VARCHAR NOT NULL,
                effective_dataset_run_id VARCHAR,
                effective_dataset_hash VARCHAR,
                retired_at VARCHAR,
                retired_reason VARCHAR,
                successor_run_id VARCHAR
            );

            CREATE TABLE quality_row_result (
                run_id VARCHAR NOT NULL,
                ordinal BIGINT NOT NULL,
                row_id VARCHAR NOT NULL,
                dataset VARCHAR NOT NULL,
                source_row BIGINT NOT NULL,
                record_label VARCHAR NOT NULL DEFAULT '',
                base_disposition VARCHAR NOT NULL DEFAULT 'CANDIDATE',
                effective_disposition VARCHAR NOT NULL,
                requires_review BOOLEAN NOT NULL,
                row_json VARCHAR NOT NULL,
                PRIMARY KEY (run_id, ordinal),
                UNIQUE (run_id, row_id)
            );

            CREATE INDEX quality_row_result_lookup
                ON quality_row_result (
                    run_id, effective_disposition, requires_review, dataset
                );

            CREATE TABLE quality_evidence_projection (
                run_id VARCHAR PRIMARY KEY,
                contract_version INTEGER NOT NULL,
                projection_json VARCHAR NOT NULL
            );

            CREATE TABLE quality_cause_member (
                run_id VARCHAR NOT NULL,
                cause_key VARCHAR NOT NULL,
                row_id VARCHAR NOT NULL,
                impact_kind VARCHAR NOT NULL,
                PRIMARY KEY (run_id, cause_key, row_id)
            );

            CREATE INDEX quality_cause_member_lookup
                ON quality_cause_member (
                    run_id, cause_key, impact_kind, row_id
                );

            CREATE TABLE quality_issue (
                run_id VARCHAR NOT NULL,
                ordinal BIGINT NOT NULL,
                issue_id VARCHAR NOT NULL,
                rule_id VARCHAR NOT NULL,
                dataset VARCHAR NOT NULL,
                row_id VARCHAR,
                policy VARCHAR NOT NULL,
                issue_json VARCHAR NOT NULL,
                PRIMARY KEY (run_id, ordinal),
                UNIQUE (run_id, issue_id)
            );

            CREATE INDEX quality_issue_lookup
                ON quality_issue (run_id, dataset, policy, row_id);

            CREATE TABLE source_accounting_entry (
                run_id VARCHAR NOT NULL,
                ordinal BIGINT NOT NULL,
                physical_dataset_id VARCHAR NOT NULL,
                source_row BIGINT NOT NULL,
                state VARCHAR NOT NULL,
                entry_json VARCHAR NOT NULL,
                PRIMARY KEY (run_id, ordinal),
                UNIQUE (run_id, physical_dataset_id, source_row)
            );

            CREATE TABLE source_accounting_link (
                run_id VARCHAR NOT NULL,
                accounting_ordinal BIGINT NOT NULL,
                row_id VARCHAR NOT NULL,
                PRIMARY KEY (run_id, accounting_ordinal, row_id)
            );

            CREATE INDEX source_accounting_link_lookup
                ON source_accounting_link (run_id, row_id);

            CREATE TABLE quality_quarantine_entry (
                run_id VARCHAR NOT NULL,
                ordinal BIGINT NOT NULL,
                entry_id VARCHAR NOT NULL,
                row_id VARCHAR NOT NULL,
                rule_id VARCHAR NOT NULL,
                entry_json VARCHAR NOT NULL,
                superseded_by_run_id VARCHAR,
                PRIMARY KEY (run_id, ordinal),
                UNIQUE (run_id, entry_id)
            );

            CREATE INDEX quality_quarantine_lookup
                ON quality_quarantine_entry (run_id, row_id, rule_id);

            CREATE TABLE quality_current (
                singleton_id INTEGER PRIMARY KEY,
                run_id VARCHAR NOT NULL
            );

            CREATE TABLE normalization_run (
                run_id VARCHAR PRIMARY KEY,
                content_hash VARCHAR NOT NULL,
                staging_run_id VARCHAR NOT NULL,
                staging_content_hash VARCHAR NOT NULL,
                quality_run_id VARCHAR NOT NULL,
                quality_content_hash VARCHAR NOT NULL,
                mapping_hash VARCHAR NOT NULL,
                schema_hash VARCHAR NOT NULL,
                policy_hash VARCHAR NOT NULL,
                retention_context_hash VARCHAR NOT NULL,
                eligible_dataset_hash VARCHAR NOT NULL,
                contract_version INTEGER NOT NULL,
                evaluator_version INTEGER NOT NULL,
                status VARCHAR NOT NULL,
                lifecycle_version INTEGER NOT NULL,
                published_at VARCHAR NOT NULL,
                published_by VARCHAR NOT NULL,
                eligible_record_count BIGINT NOT NULL,
                changed_record_count BIGINT NOT NULL,
                automatic_group_count BIGINT NOT NULL,
                decision_group_count BIGINT NOT NULL,
                set_aside_record_count BIGINT NOT NULL,
                evaluation_json VARCHAR NOT NULL,
                dry_run_json VARCHAR NOT NULL,
                effective_dataset_run_id VARCHAR,
                effective_dataset_hash VARCHAR,
                retired_at VARCHAR,
                retired_reason VARCHAR,
                successor_run_id VARCHAR,
                reviewed_group_count BIGINT NOT NULL
            );

            CREATE TABLE normalization_effect (
                run_id VARCHAR NOT NULL,
                ordinal BIGINT NOT NULL,
                effect_id VARCHAR NOT NULL,
                group_id VARCHAR NOT NULL,
                row_id VARCHAR NOT NULL,
                dataset VARCHAR NOT NULL,
                source_row BIGINT NOT NULL,
                target_field VARCHAR NOT NULL,
                eligible BOOLEAN NOT NULL,
                effect_json VARCHAR NOT NULL,
                PRIMARY KEY (run_id, ordinal),
                UNIQUE (run_id, effect_id)
            );

            CREATE INDEX normalization_effect_lookup
                ON normalization_effect (
                    run_id, group_id, eligible, dataset, source_row
                );

            CREATE TABLE normalization_group (
                run_id VARCHAR NOT NULL,
                ordinal BIGINT NOT NULL,
                group_id VARCHAR NOT NULL,
                kind VARCHAR NOT NULL,
                outcome VARCHAR NOT NULL,
                dataset VARCHAR NOT NULL,
                target_field VARCHAR NOT NULL,
                requires_decision BOOLEAN NOT NULL,
                group_json VARCHAR NOT NULL,
                PRIMARY KEY (run_id, ordinal),
                UNIQUE (run_id, group_id)
            );

            CREATE INDEX normalization_group_lookup
                ON normalization_group (
                    run_id, requires_decision, dataset, target_field
                );

            CREATE TABLE normalization_transition (
                run_id VARCHAR NOT NULL,
                lifecycle_version INTEGER NOT NULL,
                event_type VARCHAR NOT NULL,
                occurred_at VARCHAR NOT NULL,
                actor VARCHAR NOT NULL,
                state_json VARCHAR NOT NULL,
                PRIMARY KEY (run_id, lifecycle_version)
            );

            CREATE TABLE normalization_current (
                singleton_id INTEGER PRIMARY KEY,
                run_id VARCHAR NOT NULL
            );

            CREATE TABLE transformation_impact_run (
                singleton_id INTEGER PRIMARY KEY,
                identity_hash VARCHAR NOT NULL,
                physical_selection_hash VARCHAR NOT NULL,
                source_selection_hash VARCHAR NOT NULL,
                mapping_content_hash VARCHAR NOT NULL,
                schema_hash VARCHAR NOT NULL,
                derived_plan_hash VARCHAR,
                contract_version INTEGER NOT NULL,
                evaluator_version INTEGER NOT NULL,
                created_at VARCHAR NOT NULL,
                created_by VARCHAR NOT NULL,
                affected_row_count BIGINT NOT NULL,
                evaluated_count BIGINT NOT NULL,
                changed_count BIGINT NOT NULL,
                fallback_count BIGINT NOT NULL,
                null_count BIGINT NOT NULL,
                invalid_count BIGINT NOT NULL,
                provided_count BIGINT NOT NULL,
                unchanged_count BIGINT NOT NULL,
                field_counts_json VARCHAR
            );

            CREATE TABLE transformation_impact_row (
                ordinal BIGINT PRIMARY KEY,
                dataset VARCHAR NOT NULL,
                source_row BIGINT NOT NULL,
                source_column VARCHAR NOT NULL,
                target_field VARCHAR NOT NULL,
                raw_value VARCHAR NOT NULL,
                proposed_value VARCHAR NOT NULL,
                rules VARCHAR NOT NULL,
                outcome VARCHAR NOT NULL,
                message VARCHAR NOT NULL
            );

            CREATE INDEX transformation_impact_row_lookup
                ON transformation_impact_row (
                    dataset, outcome, target_field, ordinal
                );

            CREATE TABLE transformation_rule_impact (
                rule_fingerprint VARCHAR PRIMARY KEY,
                dataset_id VARCHAR NOT NULL,
                target_field VARCHAR NOT NULL,
                rule_kind VARCHAR NOT NULL,
                evaluated_value_count BIGINT NOT NULL,
                matched_value_count BIGINT NOT NULL,
                changed_value_count BIGINT NOT NULL
            );

            CREATE TABLE transformation_rule_acknowledgement (
                identity_hash VARCHAR NOT NULL,
                rule_fingerprint VARCHAR NOT NULL,
                acknowledged_at VARCHAR NOT NULL,
                acknowledged_by VARCHAR NOT NULL,
                PRIMARY KEY (identity_hash, rule_fingerprint)
            );

            CREATE TABLE readiness_run (
                run_id VARCHAR PRIMARY KEY,
                mapping_id VARCHAR NOT NULL,
                mapping_version INTEGER NOT NULL,
                mapping_content_hash VARCHAR NOT NULL,
                target_hash VARCHAR NOT NULL,
                staging_run_id VARCHAR NOT NULL,
                staging_content_hash VARCHAR NOT NULL,
                quality_run_id VARCHAR NOT NULL,
                quality_content_hash VARCHAR NOT NULL,
                checked_at VARCHAR NOT NULL,
                checked_by VARCHAR NOT NULL,
                report_json VARCHAR NOT NULL,
                normalization_run_id VARCHAR DEFAULT '',
                normalization_content_hash VARCHAR DEFAULT '',
                normalization_lifecycle_version BIGINT DEFAULT 0,
                eligible_dataset_hash VARCHAR DEFAULT '',
                frozen_input_hash VARCHAR DEFAULT '',
                requirement_plan_hash VARCHAR DEFAULT '',
                metadata_snapshot_hash VARCHAR DEFAULT '',
                record_snapshot_hash VARCHAR DEFAULT '',
                result_hash VARCHAR DEFAULT '',
                manifest_hash VARCHAR DEFAULT ''
            );

            CREATE TABLE audit_event (
                event_id BIGINT PRIMARY KEY,
                event_type VARCHAR NOT NULL,
                workspace_revision INTEGER NOT NULL,
                occurred_at VARCHAR NOT NULL,
                detail VARCHAR NOT NULL,
                actor_issuer VARCHAR NOT NULL,
                actor_subject VARCHAR NOT NULL,
                actor_display_name VARCHAR NOT NULL
            );

            CREATE SEQUENCE audit_event_sequence START 1;
            """
        )
        create_odoo_company_bindings(connection)
        create_saved_source_company_schema(connection)
        create_schema_migration_ledger(connection)
        create_transfer_navigation(connection)
        create_preflight_schema(connection)
        create_advanced_coverage_schema(connection)
        create_preparation_session_schema(connection)
        create_execution_schema(connection)
        create_operator_error_schema(connection)
        create_reconciliation_schema(connection)
        create_source_snapshot_schema(connection)
        create_prepared_snapshot_schema(connection)
        create_derived_value_artifact_schema(connection)
        create_recipe_compilation_schema(connection)
        create_supporting_lookup_schema(connection)
        create_supporting_review_schema(connection)
        create_supporting_review_summary_schema(connection)
        create_business_intent_schema(connection)
        create_business_intent_assessment_schema(connection)
        create_relationship_choice_schema(connection)
        _create_row_inclusion_review_schema(connection)
        create_cross_store_coordination_schema(connection)
        create_load_control_schema(connection)

    def _ensure_workspace_database_schema(
        self,
        connection: duckdb.DuckDBPyConnection,
    ) -> None:
        """Upgrade the recognized generation, then require its exact schema."""

        self._validate_or_upgrade_workspace_schema(connection)

    def _validate_or_upgrade_workspace_schema(
        self,
        connection: duckdb.DuckDBPyConnection,
    ) -> None:
        """Perform one exact validation or forward upgrade."""

        try:
            ensure_current_schema(
                connection,
                expected_generation=SCHEMA_GENERATION,
                baseline_version=SCHEMA_BASELINE_VERSION,
                target_version=SCHEMA_VERSION,
                upgrades=WORKSPACE_ENGINE_UPGRADES,
                validate_current=lambda: self._validate_current_workspace_schema(
                    connection
                ),
                compatibility_error=lambda: WorkspaceStateCompatibilityError(
                    _UNSUPPORTED_WORKSPACE_MESSAGE
                ),
            )
        except WorkspaceStateCompatibilityError:
            raise
        except duckdb.Error as error:
            raise WorkspaceStateCompatibilityError(
                _UNSUPPORTED_WORKSPACE_MESSAGE
            ) from error

    def _validate_current_workspace_schema(
        self,
        connection: duckdb.DuckDBPyConnection,
    ) -> None:
        try:
            tables = frozenset(
                str(item[0])
                for item in connection.execute("SHOW TABLES").fetchall()
            )
        except duckdb.Error as error:
            raise WorkspaceStateCompatibilityError(
                _UNSUPPORTED_WORKSPACE_MESSAGE
            ) from error
        if tables != _WORKSPACE_ENGINE_TABLES:
            raise WorkspaceStateCompatibilityError(_UNSUPPORTED_WORKSPACE_MESSAGE)
        try:
            table_columns = read_table_columns(connection)
        except duckdb.Error as error:
            raise WorkspaceStateCompatibilityError(
                _UNSUPPORTED_WORKSPACE_MESSAGE
            ) from error
        if "field_counts_json" not in table_columns.get("transformation_impact_run", ()):
            raise WorkspaceStateCompatibilityError(_UNSUPPORTED_WORKSPACE_MESSAGE)
        for table, expected in (
            ("schema_migration", _SCHEMA_MIGRATION_COLUMNS),
            ("workspace_projection_cache", _WORKSPACE_PROJECTION_COLUMNS),
            ("transfer_navigation", ("singleton_id", *PROGRESS_COLUMNS)),
            ("execution_load_control", ("run_id", "control_json")),
            ("execution_load_control_event", ("run_id", "ordinal", "control_json")),
            ("execution_rejected_transport", ("run_id", "transport_batch", "rejection_json")),
            ("execution_operator_error", OPERATOR_ERROR_COLUMNS),
            ("odoo_company_binding", ("binding_hash", "selection_json")),
            ("odoo_saved_source_company", SAVED_SOURCE_COMPANY_COLUMNS),
            ("audit_event", _AUDIT_EVENT_COLUMNS),
            (
                "mapping_validation_current",
                ("mapping_id", "version", "validation_hash", "operation_id", "access_hash"),
            ),
            (
                "mapping_mutation_receipt",
                _MAPPING_MUTATION_RECEIPT_COLUMNS,
            ),
            (
                "matching_order_preference",
                _MATCHING_ORDER_PREFERENCE_COLUMNS,
            ),
            ("matching_order_check", _MATCHING_ORDER_CHECK_COLUMNS),
            (
                "matching_order_check_attempt",
                _MATCHING_ORDER_CHECK_ATTEMPT_COLUMNS,
            ),
            (
                "matching_order_protected_identity_choice",
                _MATCHING_ORDER_PROTECTED_IDENTITY_CHOICE_COLUMNS,
            ),
            ("matching_order_protected_relationship_choice", RELATIONSHIP_CHOICE_COLUMNS),
            (
                "mapping_row_inclusion_review",
                _ROW_INCLUSION_REVIEW_COLUMNS,
            ),
            (
                "mapping_row_inclusion_review_row",
                _ROW_INCLUSION_REVIEW_ROW_COLUMNS,
            ),
            (
                "mapping_row_inclusion_confirmation",
                _ROW_INCLUSION_CONFIRMATION_COLUMNS,
            ),
            (
                "odoo_capture_selection_current",
                _ODOO_CAPTURE_SELECTION_CURRENT_COLUMNS,
            ),
            (
                "odoo_capture_manifest_current",
                _ODOO_CAPTURE_MANIFEST_CURRENT_COLUMNS,
            ),
            (
                "odoo_relationship_scope_revision",
                _ODOO_RELATIONSHIP_SCOPE_REVISION_COLUMNS,
            ),
            (
                "odoo_relationship_scope_current",
                _ODOO_RELATIONSHIP_SCOPE_CURRENT_COLUMNS,
            ),
            ("normalization_run", _NORMALIZATION_RUN_COLUMNS),
            (
                "preflight_execution_projection",
                _PREFLIGHT_EXECUTION_PROJECTION_COLUMNS,
            ),
            ("cross_store_data_receipt", CROSS_STORE_DATA_RECEIPT_COLUMNS),
            ("workspace_fence", WORKSPACE_FENCE_COLUMNS),
            ("supporting_data_review", SUPPORTING_REVIEW_COLUMNS),
            ("supporting_review_projection", SUPPORTING_REVIEW_SUMMARY_COLUMNS),
            ("business_intent_revision", BUSINESS_INTENT_COLUMNS),
            *BUSINESS_ASSESSMENT_TABLES.items(),
        ):
            if table_columns.get(table, ()) != expected:
                raise WorkspaceStateCompatibilityError(
                    _UNSUPPORTED_WORKSPACE_MESSAGE
                )


def _create_row_inclusion_review_schema(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    """Create protected Stage-3 row-admission review evidence."""

    connection.execute(
        """
        CREATE TABLE mapping_row_inclusion_review (
            snapshot_hash VARCHAR PRIMARY KEY,
            identity_hash VARCHAR NOT NULL,
            physical_selection_hash VARCHAR NOT NULL,
            source_selection_hash VARCHAR NOT NULL,
            mapping_content_hash VARCHAR NOT NULL,
            schema_hash VARCHAR NOT NULL,
            derived_plan_hash VARCHAR,
            evaluator_version INTEGER NOT NULL,
            checked_at VARCHAR NOT NULL,
            checked_by VARCHAR NOT NULL,
            snapshot_json VARCHAR NOT NULL
        );
        CREATE TABLE mapping_row_inclusion_review_row (
            snapshot_hash VARCHAR NOT NULL,
            ordinal BIGINT NOT NULL,
            dataset_id VARCHAR NOT NULL,
            dataset_name VARCHAR NOT NULL,
            source_row BIGINT NOT NULL,
            values_json VARCHAR NOT NULL,
            outcome VARCHAR NOT NULL,
            rule_sentence VARCHAR NOT NULL,
            message VARCHAR NOT NULL,
            PRIMARY KEY (snapshot_hash, ordinal)
        );
        CREATE INDEX mapping_row_inclusion_review_row_lookup
            ON mapping_row_inclusion_review_row (
                snapshot_hash, outcome, dataset_id, ordinal
            );
        CREATE TABLE mapping_row_inclusion_current (
            singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
            snapshot_hash VARCHAR NOT NULL
        );
        CREATE TABLE mapping_row_inclusion_confirmation (
            snapshot_hash VARCHAR PRIMARY KEY,
            mapping_content_hash VARCHAR NOT NULL,
            source_selection_hash VARCHAR NOT NULL,
            confirmed_at VARCHAR NOT NULL,
            confirmed_by VARCHAR NOT NULL
        );
        """
    )


def _upgrade_identity_group_review(connection: duckdb.DuckDBPyConnection) -> None:
    """Add empty membership headers; existing checks require a fresh explicit check."""
    connection.execute("ALTER TABLE matching_order_protected_identity_choice ADD COLUMN group_hash VARCHAR DEFAULT ''")
    connection.execute("ALTER TABLE matching_order_protected_identity_choice ADD COLUMN member_origin VARCHAR DEFAULT ''")
    connection.execute("ALTER TABLE matching_order_protected_identity_choice ADD COLUMN member_position BIGINT DEFAULT 0")
    connection.execute("ALTER TABLE matching_order_protected_identity_choice ADD COLUMN source_match_count BIGINT DEFAULT 0")
    connection.execute("CREATE INDEX matching_order_protected_identity_group_lookup ON matching_order_protected_identity_choice (check_id, group_hash, ordinal)")


def _upgrade_transformation_field_counts(connection: duckdb.DuckDBPyConnection) -> None:
    """Leave historical snapshots intact and their absent field counts unknown."""
    connection.execute("ALTER TABLE transformation_impact_run ADD COLUMN IF NOT EXISTS field_counts_json VARCHAR")


def _upgrade_current_mapping_validation(connection: duckdb.DuckDBPyConnection) -> None:
    """Preserve the previously selected validation for every mapping version."""
    connection.execute(_CREATE_MAPPING_VALIDATION_CURRENT)
    connection.execute(
        """
        INSERT INTO mapping_validation_current (mapping_id, version, validation_hash)
        SELECT DISTINCT ON (mapping_id, version) mapping_id, version, validation_hash
          FROM mapping_validation
         ORDER BY mapping_id, version, created_at DESC, validation_hash
        """
    )


WORKSPACE_ENGINE_UPGRADES: dict[int, ForwardSchemaUpgrade] = {
    1: ForwardSchemaUpgrade("matching-identity-group-members-v2", _upgrade_identity_group_review),
    2: ForwardSchemaUpgrade("matching-relationship-choices-v3", create_relationship_choice_schema),
    3: ForwardSchemaUpgrade("execution-load-control-v4", create_load_control_schema),
    4: ForwardSchemaUpgrade("execution-load-control-events-v5", create_load_control_event_schema),
    5: ForwardSchemaUpgrade("transformation-field-counts-v6", _upgrade_transformation_field_counts),
    6: ForwardSchemaUpgrade("saved-odoo-source-company-v7", create_saved_source_company_schema),
    7: ForwardSchemaUpgrade("private-operator-errors-v8", create_operator_error_schema),
    9: ForwardSchemaUpgrade("transfer-navigation-v10", upgrade_transfer_navigation),
    8: ForwardSchemaUpgrade("current-mapping-validation-v9", _upgrade_current_mapping_validation),
    10: ForwardSchemaUpgrade("transfer-navigation-versions-v11", upgrade_transfer_navigation_versions),
}
