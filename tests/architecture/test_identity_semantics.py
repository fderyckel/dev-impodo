"""Make the current identity vocabulary and ambiguity gate executable."""

from __future__ import annotations

from tests.support.paths import REPOSITORY_ROOT

import ast
from pathlib import Path
import unittest


ROOT = REPOSITORY_ROOT


CANONICAL_IDENTITY_FIELDS = {
    ("src/impodo/domain/project/models.py", "MigrationProject"): {
        "project_id",
    },
    ("src/impodo/domain/data_version/models.py", "DataVersion"): {
        "project_id",
        "data_version_id",
    },
    ("src/impodo/domain/run/models.py", "MigrationRun"): {
        "project_id",
        "data_version_id",
        "migration_run_id",
    },
    ("src/impodo/domain/run/setup.py", "MigrationRunTargetSetup"): {
        "project_id",
        "migration_run_id",
    },
    ("src/impodo/domain/workspace/models.py", "MigrationWorkspace"): {
        "project_id",
        "data_version_id",
        "migration_run_id",
        "workspace_id",
        "recipe_application_id",
    },
    ("src/impodo/application/workspace/access.py", "WorkspaceAccessContext"): {
        "project_id",
        "data_version_id",
        "migration_run_id",
        "workspace_id",
        "recipe_application_id",
    },
    ("src/impodo/domain/odoo_saved_data.py", "SavedOdooDataDefinition"): {
        "project_id", "saved_data_id", "source_workspace_id",
    },
    ("src/impodo/domain/odoo_saved_data.py", "SavedOdooDataVersion"): {
        "project_id", "saved_data_id", "workspace_id", "data_version_id",
    },
    ("src/impodo/domain/odoo_saved_company_data.py", "SavedOdooCompanyDataVersion"): {
        "project_id", "saved_data_id", "workspace_id", "data_version_id", "operation_id",
    },
    ("src/impodo/domain/odoo_saved_data_retention.py", "SavedOdooVersionRetirement"): {
        "project_id", "saved_data_id", "data_version_id", "operation_id",
    },
    ("src/impodo/domain/odoo_saved_data_retention.py", "SavedOdooVersionUse"): {
        "project_id", "saved_data_id", "data_version_id", "workspace_id", "use_id",
    },
    ("src/impodo/domain/odoo_saved_cleanup.py", "SavedOdooRetiredCleanupContext"): {
        "project_id", "saved_data_id", "data_version_id", "workspace_id",
    },
    ("src/impodo/domain/odoo_saved_data.py", "SavedOdooRestoreBinding"): {
        "project_id", "saved_data_id", "workspace_id", "source_workspace_id",
        "data_version_id", "generation_id",
    },
    ("src/impodo/domain/odoo_saved_data.py", "SavedOdooRestoreProfile"): {
        "project_id", "saved_data_id", "profile_id", "credential_workspace_id",
    },
    ("src/impodo/domain/odoo_database_binding.py", "OdooDatabaseBinding"): {
        "project_id", "workspace_id", "organization_id",
    },
    ("src/impodo/domain/odoo/company_capture_manifest.py", "OdooCompanyCaptureManifest"): {
        "project_id", "data_version_id",
    },
    ("src/impodo/application/data_version/company_group_draft_contracts.py", "CompanyGroupDraftOwner"): {
        "group_id", "project_id", "data_version_id", "source_workspace_id", "destination_workspace_id",
    },
    ("src/impodo/application/data_version/company_group_child_contracts.py", "CompanyGroupChildDraftRequest"): {
        "group_id", "project_id", "data_version_id", "operation_id",
    },
    ("src/impodo/application/data_version/company_group_child_contracts.py", "CompanyGroupChildDraft"): {
        "migration_run_id", "workspace_id",
    },
    ("src/impodo/application/data_version/company_acceptance_receipt.py", "CompanySourceAcceptanceReceipt"): {
        "project_id", "data_version_id", "source_workspace_id", "organization_id",
    },
    ("src/impodo/domain/odoo/source_company_scope.py", "OdooSourceCompanyScope"): {
        "project_id", "data_version_id",
    },
}


TRUE_PROJECT_ID_TYPES = frozenset(
    {
        # This diagnostic reference is the authorized parent Project, while
        # workspace_id remains the identity of the captured settings.
        "web/diagnostic_settings.py::DiagnosticSettingsSnapshot",
        "application/data_version/source_packages.py::DataVersionSourcePackage",
        "application/data_version/source_packages.py::WorkspaceSourceProjection",
        "application/preflight_attempts.py::PreflightComparisonRequest",
        "domain/data_version/models.py::DataVersion",
        "domain/odoo_saved_data.py::SavedOdooDataDefinition",
        "domain/odoo_saved_data.py::SavedOdooCaptureOperation",
        "domain/odoo_saved_data.py::SavedOdooDataVersion",
        "domain/odoo_saved_company_data.py::SavedOdooCompanyDataVersion",
        # Receiving Project ownership, never the archive sender or source workspace.
        "application/odoo_saved_company_archive.py::RetainedCompanyArchiveImport",
        # Review cache uses one authenticated Project and a separate workspace identity.
        "web/company_destination_review.py::CompanyDestinationReviewKey",
        "application/odoo_saved_company_data_service.py::_RefreshRequest",
        "domain/odoo_saved_data_retention.py::SavedOdooVersionRetirement",
        "domain/odoo_saved_data_retention.py::SavedOdooVersionUse",
        "domain/odoo_saved_cleanup.py::SavedOdooRetiredCleanupContext",
        "domain/odoo_saved_data.py::SavedOdooRestoreBinding",
        "domain/odoo_saved_data.py::SavedOdooRestoreProfile",
        "domain/odoo_database_binding.py::OdooDatabaseBinding",
        # The protected Project evidence belongs to the named DataVersion,
        # not to the workspace requesting it.
        "domain/odoo/source_company_scope.py::OdooSourceCompanyScope",
        "domain/odoo/company_capture_manifest.py::OdooCompanyCaptureManifest",
        "application/data_version/company_acceptance_receipt.py::CompanySourceAcceptanceReceipt",
        # Receiver-owned archived DataVersion, never the sender Project.
        "application/data_version/company_acceptance_receipt.py::CompanyArchiveSourceAcceptanceReceipt",
        "application/data_version/company_group_draft_contracts.py::CompanyGroupDraftOwner",
        "application/data_version/company_group_child_contracts.py::CompanyGroupChildDraftRequest",
        "domain/cutover/models.py::ApplicationQualificationEvidence",
        "domain/cutover/models.py::CutoverPlan",
        "domain/cutover/models.py::CutoverPlanQualification",
        "domain/cutover/models.py::CutoverPlanRevision",
        "domain/cutover/models.py::ProjectCutoverSelection",
        "domain/cutover/models.py::RecipeApplicationQualification",
        "domain/project/catalogue.py::ProjectCatalogueCursor",
        "domain/project/catalogue.py::ProjectCatalogueRecord",
        "domain/project/foundation.py::MigrationOperationIntent",
        "domain/run/production.py::ProductionRunBinding",
        "domain/run/production_values.py::ProductionRunValues",
        "domain/shared/coordination.py::ControlPlaneProjectionReceipt",
        "domain/shared/coordination.py::DataPlaneOperationReceipt",
        "domain/shared/coordination.py::OperationRequest",
        "domain/shared/coordination.py::WorkspaceLease",
        "domain/shared/jobs.py::DurableJobRequest",
        "domain/shared/retention.py::MinimalDeletionReceipt",
        "domain/shared/retention.py::ProjectDeletionRequest",
        "domain/shared/retention.py::ProjectDeletionResult",
        "domain/shared/retention.py::ProjectRetentionSelection",
        "application/run/setup_service.py::RunSetupSelection",
        "application/run/recipe_run_jobs.py::RecipeRunJob",
        "application/odoo_saved_data_jobs.py::SavedOdooJob",
        "application/run/odoo_requirements.py::SelectedRunSetup",
        "domain/project/models.py::MigrationProject",
        "domain/project/models.py::MigrationProjectSummary",
        "domain/run/contracts.py::MigrationRunRequirementPlan",
        "domain/run/contracts.py::RunRecipeApplication",
        "domain/run/contracts.py::RunTargetBinding",
        "domain/run/models.py::MigrationRun",
        "domain/run/setup.py::MigrationRunTargetSetup",
        "domain/workspace/models.py::MigrationWorkspace",
        "domain/run/test_setup.py::TestRunValues",
        "domain/run/test_setup.py::TestRunSetupBinding",
        "application/workspace/preparation/job_models.py::PreparationWorkspace",
        "application/workspace/views.py::WorkspaceOwnerView",
        "domain/recipe/models.py::Recipe",
        "application/workspace/access.py::WorkspaceAccessContext",
        "application/cutover_plan_service.py::IntegratedQualificationReview",
        "application/run/planning_models.py::IntegratedRunReview",
        "application/recipe_publication_service.py::RecipeDraft",
        "application/correction_orchestration.py::CorrectionBinding",
        "application/correction_orchestration.py::StoredConfirmation",
        "application/correction_orchestration.py::StoredOrigin",
        "application/correction_orchestration.py::StoredPlan",
        "application/correction_orchestration.py::StoredTargetIndex",
        "application/correction_workflow.py::CorrectionJourneyView",
        "application/correction_workflow.py::_StoredConfirmationReference",
        "application/correction_workflow.py::_StoredOriginReference",
        "application/correction_workflow.py::_StoredPlanReference",
        "application/correction_workflow.py::_StoredTargetIndexReference",
        "adapters/protected_correction_store.py::StoredCorrectionConfirmation",
        "adapters/protected_correction_store.py::StoredCorrectionOrigin",
        "adapters/protected_correction_store.py::StoredCorrectionPlan",
        "adapters/protected_correction_store.py::StoredCorrectionTargetIndex",
        "domain/correction.py::CorrectionPlan",
        "domain/correction_execution.py::CorrectionExecutionSnapshot",
        "domain/correction_origin.py::CorrectionOriginManifest",
        "domain/correction_origin.py::CorrectionTargetIndex",
    }
)


REMOVED_AMBIGUITY_COUNTS = {
    "workspace route declarations using project_id": 0,
    "workspace URL expressions using project.project_id": 0,
    "WorkspaceState values named project": 0,
}


CURRENT_IDENTITY_SURFACES = {
    "protected source company choice": (
        ("src/impodo/domain/odoo/source_company_scope.py", "class OdooSourceCompanyScope"),
        ("src/impodo/application/data_version/odoo_company_scope.py", "class DataVersionOdooCompanyScopeService"),
    ),
    "saved Odoo capture and restore ownership": (
        ("src/impodo/domain/odoo_saved_data.py", "class SavedOdooDataDefinition"),
        ("src/impodo/domain/odoo_saved_data.py", "class SavedOdooDataVersion"),
        ("src/impodo/domain/odoo_saved_company_data.py", "class SavedOdooCompanyDataVersion"),
        ("src/impodo/domain/odoo_saved_data_retention.py", "class SavedOdooVersionRetirement"),
        ("src/impodo/domain/odoo_saved_data_retention.py", "class SavedOdooVersionUse"),
        ("src/impodo/domain/odoo_saved_cleanup.py", "class SavedOdooRetiredCleanupContext"),
        ("src/impodo/domain/odoo_saved_data.py", "class SavedOdooRestoreBinding"),
        ("src/impodo/domain/odoo_saved_data.py", "class SavedOdooRestoreProfile"),
        ("src/impodo/application/odoo_saved_data_jobs.py", "class SavedOdooJob"),
    ),
    "semantic hashes and portable payloads": (
        ("src/impodo/domain/workspace/contracts.py", "class SourceSelection"),
        ("src/impodo/domain/workspace/contracts.py", "class OdooModelCatalog"),
        ("src/impodo/domain/workspace/contracts.py", "class OdooSchemaCatalog"),
        ("src/impodo/domain/workspace/contracts.py", "class MappingWorkingDraft"),
    ),
    "persisted workspace identity": (
        ("src/impodo/domain/workspace/workbench.py", "class WorkspaceState"),
        (
            "src/impodo/adapters/duckdb/workspace_state_repository.py",
            '"workspace_id": workspace.workspace_id',
        ),
        (
            "src/impodo/adapters/duckdb/migration_workspace_state_repository.py",
            "get_migration_workspace(workspace_id)",
        ),
    ),
    "schema generations": (
        (
            "src/impodo/adapters/duckdb/schema/migration_registry.py",
            "MIGRATION_REGISTRY_GENERATION",
        ),
        (
            "src/impodo/adapters/duckdb/schema/data_version_store.py",
            "DATA_VERSION_STORE_GENERATION",
        ),
        (
            "src/impodo/adapters/duckdb/schema/migration_workspace_store.py",
            "MIGRATION_WORKSPACE_GENERATION",
        ),
        (
            "src/impodo/adapters/duckdb/constants.py",
            "SCHEMA_GENERATION",
        ),
    ),
    "operation and revision requests": (
        (
            "src/impodo/domain/project/foundation.py",
            "class MigrationOperationIntent",
        ),
        (
            "src/impodo/application/preflight_attempts.py",
            "class PreflightComparisonRequest",
        ),
        (
            "src/impodo/application/workspace/service.py",
            "expected_workspace_revision",
        ),
        (
            "src/impodo/application/data_version/service.py",
            "expected_workspace_revision",
        ),
        (
            "src/impodo/application/run/service.py",
            "expected_workspace_revision",
        ),
    ),
    "background job packets": (
        ("src/impodo/domain/shared/jobs.py", "class JobRequest"),
        (
            "src/impodo/application/workspace/preparation/job_models.py",
            "class PreparationWorkspace",
        ),
        (
            "src/impodo/application/workspace/execution/job_models.py",
            "class LoadJob",
        ),
        (
            "src/impodo/application/workspace/odoo_capture_jobs.py",
            "class OdooCaptureJob",
        ),
    ),
    "workspace-scoped browser session state": (
        ("src/impodo/adapters/odoo/local_stack.py", "def forget_workspace"),
        ("src/impodo/adapters/odoo/local_stack.py", "workspace_id: str"),
    ),
    "browser forms and links": (
        (
            "src/impodo/web/templates/workspace_sources.html",
            "/workspaces/{{ workspace_id }}",
        ),
        (
            "src/impodo/web/templates/mapping/page.html",
            "/workspaces/{{ workspace_id }}",
        ),
        *(
            (
                f"src/impodo/web/templates/{partial}",
                "/workspaces/{{ workspace_id }}",
            )
            for partial in (
                "final_review/_prepared.html",
                "final_review/_compare.html",
                "final_review/_results.html",
                "final_review/_result_actions.html",
                "final_review/_load_handoff.html",
                "final_review/_quality_rows.html",
                "final_review/_comparison_rows.html",
                "final_review/_outside.html",
                "final_review/_attention_download.html",
                "final_review/_unprepared.html",
                "transfer/_review_policies.html",
                "transfer/_review_approval.html",
            )
        ),
    ),
}


class IdentitySemanticsTests(unittest.TestCase):
    def test_canonical_ownership_matrix_uses_exact_identity_names(self) -> None:
        for (path, class_name), expected in CANONICAL_IDENTITY_FIELDS.items():
            fields = _class_annotation_fields(path, class_name)
            self.assertTrue(
                expected.issubset(fields),
                f"{class_name} is missing {sorted(expected - fields)}",
            )

        project_fields = _class_annotation_fields(
            "src/impodo/domain/project/models.py",
            "MigrationProject",
        )
        self.assertNotIn("workspace_id", project_fields)
        self.assertNotIn("recipe_id", project_fields)

    def test_every_typed_project_id_has_one_classified_meaning(self) -> None:
        self.assertEqual(
            _typed_project_identity_types(),
            TRUE_PROJECT_ID_TYPES,
        )

    def test_workspace_state_uses_its_actual_identity(self) -> None:
        fields = _class_annotation_fields(
            "src/impodo/domain/workspace/workbench.py",
            "WorkspaceState",
        )
        self.assertIn("workspace_id", fields)
        self.assertNotIn("project_id", fields)

    def test_source_and_workspace_evidence_use_their_actual_owners(self) -> None:
        for path, class_name in (
            ("src/impodo/domain/workspace/contracts.py", "SourceSelection"),
            ("src/impodo/domain/source_snapshot.py", "SourceSnapshot"),
            ("src/impodo/domain/odoo_capture.py", "OdooCaptureSelection"),
            ("src/impodo/domain/odoo_provenance.py", "OdooCaptureManifest"),
        ):
            with self.subTest(class_name=class_name):
                fields = _class_annotation_fields(path, class_name)
                self.assertIn("data_version_id", fields)
                self.assertNotIn("project_id", fields)
                self.assertNotIn("workspace_id", fields)

        for path, class_name in (
            ("src/impodo/domain/prepared_snapshot.py", "PreparedSnapshot"),
            ("src/impodo/domain/execution_snapshot.py", "ExecutionSnapshot"),
            ("src/impodo/domain/reconciliation.py", "ReconciliationRun"),
        ):
            with self.subTest(class_name=class_name):
                fields = _class_annotation_fields(path, class_name)
                self.assertIn("workspace_id", fields)
                self.assertNotIn("project_id", fields)

        run_reference_fields = _class_annotation_fields(
            "src/impodo/domain/run/contracts.py",
            "MigrationRunReferenceBundle",
        )
        self.assertIn("migration_run_id", run_reference_fields)
        self.assertIn("source_workspace_id", run_reference_fields)
        self.assertNotIn("project_id", run_reference_fields)
        self.assertNotIn("workspace_id", run_reference_fields)

        run_schema_fields = _class_annotation_fields(
            "src/impodo/domain/run/contracts.py",
            "MigrationRunTargetSchema",
        )
        self.assertIn("migration_run_id", run_schema_fields)
        self.assertNotIn("project_id", run_schema_fields)
        self.assertNotIn("workspace_id", run_schema_fields)

    def test_artifact_ports_expose_explicit_owners_without_alias_adapter(self) -> None:
        artifact_text = (ROOT / "src/impodo/application/shared/artifacts.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("class DataVersionSourceArtifactStore", artifact_text)
        self.assertIn("class WorkspaceArtifactStore", artifact_text)
        self.assertNotIn("project_id", artifact_text)
        self.assertFalse(
            (ROOT / "src/impodo/adapters/data_version_artifact_store.py").exists()
        )

    def test_identity_ambiguity_is_removed(self) -> None:
        self.assertEqual(_current_ambiguity_counts(), REMOVED_AMBIGUITY_COUNTS)

    def test_background_jobs_use_workspace_identity(self) -> None:
        for path, class_name in (
            ("src/impodo/domain/shared/jobs.py", "JobRequest"),
            ("src/impodo/application/workspace/execution/job_models.py", "LoadJob"),
            (
                "src/impodo/application/workspace/odoo_capture_jobs.py",
                "OdooCaptureJob",
            ),
            (
                "src/impodo/application/workspace/preparation/job_models.py",
                "PreparationJob",
            ),
        ):
            with self.subTest(class_name=class_name):
                fields = _class_annotation_fields(path, class_name)
                self.assertIn("workspace_id", fields)
                self.assertNotIn("project_id", fields)
                self.assertNotIn("project_name", fields)

    def test_local_stack_session_state_uses_workspace_identity(self) -> None:
        local_stack_text = (ROOT / "src/impodo/adapters/odoo/local_stack.py").read_text(
            encoding="utf-8"
        )
        service_text = local_stack_text.split("class LocalStackService:", 1)[1]
        self.assertIn("def forget_workspace", service_text)
        self.assertNotIn("def forget_project", service_text)
        self.assertNotIn("project_id", service_text)

    def test_workspace_state_fixtures_do_not_use_project_aliases(self) -> None:
        self.assertEqual(_workspace_state_fixture_aliases(), [])

    def test_workspace_browser_surfaces_have_no_project_alias(self) -> None:
        router_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (ROOT / "src" / "impodo" / "web" / "routers").glob(
                "*.py"
            )
        )
        workspace_template_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (ROOT / "src" / "impodo" / "web" / "templates").glob(
                "workspace*.html"
            )
        )
        self.assertNotIn("/workspaces/{project_id}", router_text)
        self.assertNotIn("/workspaces/{{ project.", workspace_template_text)
        self.assertNotIn("{{ project.", workspace_template_text)

    def test_project_and_workspace_route_names_cannot_cross(self) -> None:
        python_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (ROOT / "src" / "impodo" / "web").rglob("*.py")
        )
        template_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (ROOT / "src" / "impodo" / "web" / "templates").rglob(
                "*.html"
            )
        )
        self.assertIn("/projects/{project_id}", python_text)
        self.assertIn("/workspaces/{workspace_id}", python_text)
        self.assertNotIn("/workspaces/{project_id}", python_text)
        self.assertNotIn("/projects/{workspace_id}", python_text)
        self.assertNotIn("/workspaces/{data_version_id}", python_text)
        self.assertNotIn("/projects/{{ workspace_id }}", template_text)
        self.assertNotIn("/workspaces/{{ data_version_id }}", template_text)

    def test_every_current_identity_surface_is_registered(self) -> None:
        for category, entries in CURRENT_IDENTITY_SURFACES.items():
            with self.subTest(category=category):
                self.assertGreater(len(entries), 0)
            for relative_path, marker in entries:
                with self.subTest(category=category, path=relative_path):
                    self.assertIn(
                        marker,
                        (ROOT / relative_path).read_text(encoding="utf-8"),
                    )


def _class_annotation_fields(relative_path: str, class_name: str) -> set[str]:
    tree = ast.parse((ROOT / relative_path).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {
                child.target.id
                for child in node.body
                if isinstance(child, ast.AnnAssign)
                and isinstance(child.target, ast.Name)
            }
    raise AssertionError(f"{class_name} not found in {relative_path}")


def _current_ambiguity_counts() -> dict[str, int]:
    route_count = 0
    typed_project_count = 0
    for path in (ROOT / "src" / "impodo").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "/workspaces/{project_id}" in node.value
            ):
                route_count += node.value.count("/workspaces/{project_id}")
            if isinstance(node, ast.AnnAssign):
                if (
                    isinstance(node.target, ast.Name)
                    and node.target.id == "project"
                    and "WorkspaceState" in ast.unparse(node.annotation)
                ):
                    typed_project_count += 1
            if isinstance(node, ast.arg) and node.annotation is not None:
                if (
                    node.arg == "project"
                    and "WorkspaceState" in ast.unparse(node.annotation)
                ):
                    typed_project_count += 1

    template_count = sum(
        path.read_text(encoding="utf-8").count(
            "/workspaces/{{ project.project_id }}"
        )
        for path in (ROOT / "src" / "impodo" / "web" / "templates").rglob(
            "*.html"
        )
    )
    return {
        "workspace route declarations using project_id": route_count,
        "workspace URL expressions using project.project_id": template_count,
        "WorkspaceState values named project": typed_project_count,
    }


def _typed_project_identity_types() -> frozenset[str]:
    result: set[str] = set()
    source_root = ROOT / "src" / "impodo"
    for path in source_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            fields = {
                child.target.id
                for child in node.body
                if isinstance(child, ast.AnnAssign)
                and isinstance(child.target, ast.Name)
            }
            fields.update(
                child.name
                for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                and any(
                    isinstance(decorator, ast.Name) and decorator.id == "property"
                    for decorator in child.decorator_list
                )
            )
            if "project_id" in fields:
                result.add(f"{path.relative_to(source_root).as_posix()}::{node.name}")
    return frozenset(result)


def _workspace_state_fixture_aliases() -> list[str]:
    aliases: list[str] = []
    for path in (ROOT / "tests").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            value = node.value
            if not isinstance(value, ast.Call):
                continue
            function_name = ast.unparse(value.func)
            if not function_name.endswith("WorkspaceState"):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                target_name = ast.unparse(target)
                if target_name == "project" or target_name.endswith(".project"):
                    aliases.append(
                        f"{path.relative_to(ROOT).as_posix()}:{target.lineno}"
                    )
    return sorted(aliases)
