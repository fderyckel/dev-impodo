"""Keep business-model exceptions out of the shared multi-company capture engine."""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src" / "impodo"
SHARED_MODULES = (
    "domain/odoo/company_scoped_capture.py",
    "adapters/odoo/company_scoped_capture.py",
    "application/data_version/company_scoped_capture.py",
    "application/data_version/company_capture_authoring.py",
    "application/data_version/company_capture_publication.py",
    "application/data_version/company_capture_evidence.py",
    "application/data_version/company_projection_admission.py",
    "application/data_version/company_source_projection.py",
    "application/data_version/company_group_identity_service.py",
    "application/data_version/company_context_matching_source.py",
    "application/data_version/company_context_origins.py",
    "application/data_version/company_context_relationship_scope.py",
    "application/data_version/company_context_identity_tokens.py",
    "application/data_version/company_destination_admission.py",
    "application/data_version/company_destination_mapping_service.py",
    "web/composition/company_destination_mapping.py",
    "web/composition/company_destination_setup.py",
    "web/company_destination_review.py",
    "web/presenters/company_destination.py",
    "application/data_version/company_destination_gateway.py",
    "application/data_version/company_group_matching_service.py",
    "application/data_version/company_group_matching_rules.py",
    "application/data_version/company_group_native_dispatch.py",
    "adapters/duckdb/company_group_execution_journal.py",
    "application/data_version/company_archive_source.py",
    "application/data_version/company_archive_coordinator.py",
    "adapters/duckdb/foundation_company_archive_coordinator.py",
    "web/company_group_review_jobs.py",
    "web/composition/company_saved_data.py",
    "web/routers/company_archive_destination.py",
    "application/data_version/company_group_order_review.py",
    "application/data_version/company_group_review_service.py",
    "application/data_version/company_group_operation_ownership.py",
    "application/data_version/company_group_execution_source.py",
    "application/data_version/company_group_execution_contracts.py",
    "application/data_version/company_group_execution_service.py",
    "adapters/duckdb/company_group_execution_guard.py",
    "adapters/duckdb/company_group_execution_repository.py",
    "application/data_version/company_group_native_plan.py",
    "application/data_version/company_group_native_probe.py",
    "adapters/odoo/company_group_native_probe.py",
    "application/data_version/company_mapping_selection_contracts.py",
    "application/data_version/company_mapping_selection_service.py",
    "adapters/duckdb/company_mapping_selection_repository.py",
    "adapters/protected_company_mapping_selection.py",
    "domain/odoo/company_source_authoring.py",
    "web/routers/company_source.py",
    "web/composition/company_source_capture.py",
    "web/composition/company_group_matching.py",
    "domain/workspace/transfer_review_fields.py",
    "domain/workspace/transfer_execution_rows.py",
    "application/data_version/company_group_child_plan.py",
    "application/data_version/company_group_child_masks.py",
    "application/data_version/company_group_child_compilation.py",
    "application/data_version/company_group_child_service.py",
    "application/data_version/company_group_compiled_contracts.py",
    "application/data_version/company_group_compiled_publication.py",
    "application/data_version/company_group_approval_contracts.py",
    "application/data_version/company_group_approval_service.py",
    "adapters/duckdb/company_group_approval_repository.py",
    "application/data_version/company_group_preflight.py",
    "application/transfer_preflight_service.py",
    "adapters/duckdb/company_group_compiled_repository.py",
    "adapters/protected_company_compiled_drafts.py",
    "application/data_version/company_group_operation_evidence.py",
    "application/data_version/company_group_dependency_obligations.py",
    "application/odoo_saved_company_data_comparison.py",
    "application/odoo_saved_company_data_service.py",
    "application/odoo_saved_company_archive.py",
    "adapters/duckdb/odoo_saved_company_archive.py",
    "adapters/duckdb/odoo_saved_company_archive_import.py",
    "adapters/duckdb/foundation_company_archive_import.py",
    "domain/odoo_saved_company_data.py",
    "domain/odoo/company_capture_manifest.py",
    "domain/odoo/company_capture_schema.py",
    "domain/odoo/company_source_projection.py",
    "domain/odoo/company_projection_mapping.py",
    "domain/odoo/company_group_identity.py",
    "domain/odoo/company_group_source_review.py",
    "domain/odoo/company_group_membership_review.py",
    "domain/odoo/company_destination_values.py",
    "domain/odoo/company_group_value_review.py",
    "domain/odoo/company_destination_impact_review.py",
    "domain/odoo/company_group_review_decisions.py",
    "domain/odoo/company_group_review_evidence.py",
    "adapters/protected_odoo_company_capture.py",
    "adapters/odoo/company_destination_matching.py",
    "adapters/odoo/company_destination_scalar_reads.py",
)
MODEL_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)+")


class CompanyCaptureModelIndependenceTests(unittest.TestCase):
    def test_capture_core_has_no_business_model_dispatch_or_account_fields(self):
        violations = []
        for relative in SHARED_MODULES:
            tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Constant) or not isinstance(
                    node.value, str
                ):
                    continue
                value = node.value
                # These two exact UI template names are not Odoo model names.
                if relative == "web/routers/company_source.py" and value in {
                    "workspace_company_source.html",
                    "workspace_odoo_capture_progress.html",
                }:
                    self.assertTrue((ROOT / "web" / "templates" / value).is_file())
                    continue
                if relative == "web/routers/company_archive_destination.py" and value == "project_archive_destination.html":
                    self.assertTrue((ROOT / "web" / "templates" / value).is_file())
                    continue
                # res.company is the company-scope infrastructure itself.
                if (
                    MODEL_IDENTIFIER.fullmatch(value) and value != "res.company"
                ) or value in {
                    "account_type",
                    "code_store",
                    "code_mapping_ids",
                }:
                    violations.append(f"{relative}:{node.lineno}: {value}")
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
