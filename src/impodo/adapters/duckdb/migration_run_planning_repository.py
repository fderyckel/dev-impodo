"""Persist one restart-safe integrated run and its isolated applications."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime

from impodo.domain.odoo_saved_data_retention import SavedOdooVersionRetiredError
from impodo.domain.project.foundation import (
    FaultInjector,
    MigrationConflictError,
    MigrationNotFoundError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationState,
    require_hash,
    require_uuid,
    utc_now,
)
from impodo.domain.run.contracts import (
    IntegratedRunBundle,
    IntegratedRunProgress,
    MigrationRunPlanIssue,
    MigrationRunPlanIssueLevel,
    MigrationRunReferenceBundle,
    MigrationRunRequirementPlan,
    MigrationRunTargetSchema,
    OdooModelRequirement,
    PlannedRecipeApplication,
    RecipeApplicationStatus,
    RecipeDependency,
    RecipeRevisionSelection,
    ReferenceRequirement,
    RunRecipeApplication,
    RunTargetBinding,
)
from impodo.domain.run.production import (
    ProductionRunBinding,
    ProductionRunBindingState,
)
from impodo.domain.run.test_setup import TestRunSetupBinding
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.contracts import OdooSchemaCatalog

from ...domain.coverage import ReferenceBundle
from ...domain.run.models import MigrationRun
from ...domain.serialization import canonical_json, content_hash
from .migration_foundation_repository import MigrationFoundationRepository
from .run_planning_operation_payloads import RunPlanningOperationPayloads


def _stored_mapping(value: object, field_name: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise MigrationConflictError(f"Stored {field_name} must be a mapping")
    result: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise MigrationConflictError(f"Stored {field_name} keys must be text")
        result[key] = item
    return result


def _stored_sequence(value: object, field_name: str) -> tuple[object, ...]:
    if not isinstance(value, (list, tuple)):
        raise MigrationConflictError(f"Stored {field_name} must be a sequence")
    return tuple(value)


def _stored_mappings(value: object, field_name: str) -> tuple[dict[str, object], ...]:
    return tuple(
        _stored_mapping(item, f"{field_name} item")
        for item in _stored_sequence(value, field_name)
    )


def _stored_text(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise MigrationConflictError(f"Stored {field_name} must be text")
    return value


def _stored_optional_text(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    return _stored_text(value, field_name)


def _stored_texts(value: object, field_name: str) -> tuple[str, ...]:
    return tuple(
        _stored_text(item, f"{field_name} item")
        for item in _stored_sequence(value, field_name)
    )


def _stored_integer(value: object, field_name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise MigrationConflictError(f"Stored {field_name} must be an integer")
    return value


def _stored_datetime(value: object, field_name: str) -> datetime:
    try:
        return datetime.fromisoformat(_stored_text(value, field_name))
    except ValueError as error:
        raise MigrationConflictError(f"Stored {field_name} is invalid") from error


def _stored_optional_datetime(value: object, field_name: str) -> datetime | None:
    if value is None:
        return None
    return _stored_datetime(value, field_name)


class MigrationRunPlanningRepository:
    """Own bounded Test/Production run projections and cross-store recovery."""

    def __init__(self, foundation: MigrationFoundationRepository) -> None:
        self.foundation = foundation
        self.database = foundation.database
        self.registry_path = foundation.registry_path
        self._operation_payloads = RunPlanningOperationPayloads(self)

    def provision_integrated_run(
        self,
        *,
        run: MigrationRun,
        target_binding: RunTargetBinding,
        requirement_plan: MigrationRunRequirementPlan,
        applications: tuple[PlannedRecipeApplication, ...],
        target_schema: MigrationRunTargetSchema,
        reference_bundle: MigrationRunReferenceBundle | None,
        expected_workspace_revision: int,
        operation_id: str,
        request_hash: str,
        actor: Actor,
        fault: FaultInjector | None = None,
    ) -> IntegratedRunBundle:
        """Create one run, target, plan, and all applications atomically."""

        operation_id = require_uuid(operation_id, "operation_id")
        self.foundation.require_ordinary_data_version(run.data_version_id, run.project_id)
        detail = {
            "applications": [self._planned_dict(item) for item in applications],
            "requirement_plan": requirement_plan.to_dict(),
            "run": self.foundation._run_dict(run),
            "target_binding": target_binding.to_dict(),
            "target_schema_json": target_schema.to_json(),
            "reference_bundle": (
                reference_bundle.to_portable_dict()
                if reference_bundle is not None
                else None
            ),
        }
        intent = self.foundation._reserve_intent(
            operation_id=operation_id,
            project_id=run.project_id,
            owner_kind="MIGRATION_RUN",
            owner_id=run.migration_run_id,
            kind=MigrationOperationKind.MIGRATION_RUN_PLAN,
            request_hash=require_hash(request_hash, "request_hash"),
            expected_revision=expected_workspace_revision,
            detail=detail,
            actor=actor,
        )
        stored = self._stored_plan(intent.detail)
        if intent.state is MigrationOperationState.COMMITTED:
            return self.get_bundle(intent.owner_id)

        self.foundation._fault(fault, "INTENT_RESERVED")
        self._insert_registry(
            run=stored[0],
            target_binding=stored[1],
            requirement_plan=stored[2],
            applications=stored[3],
            target_schema=stored[4],
            reference_bundle=stored[5],
            expected_workspace_revision=int(intent.expected_revision or 0),
            operation_id=operation_id,
            actor=actor,
        )
        self.foundation._fault(fault, "REGISTRY_COMMITTED")
        for item in stored[3]:
            self.database.create_workspace_store(item.workspace)
        self.foundation._fault(fault, "STORES_CREATED")
        with self.database.connect(self.registry_path) as connection:
            self.foundation._set_pending_stage(
                connection,
                operation_id,
                "APPLICATION_STORES_CREATED",
            )
        return self.get_bundle(stored[0].migration_run_id)

    def activate_test_run(
        self,
        *,
        run: MigrationRun,
        test_binding: TestRunSetupBinding,
        target_binding: RunTargetBinding,
        requirement_plan: MigrationRunRequirementPlan,
        applications: tuple[PlannedRecipeApplication, ...],
        target_schema: MigrationRunTargetSchema,
        reference_bundle: MigrationRunReferenceBundle | None,
        expected_workspace_revision: int,
        operation_id: str,
        request_hash: str,
        actor: Actor,
        fault: FaultInjector | None = None,
    ) -> IntegratedRunBundle:
        """Activate an existing setup-only Test run with fresh evidence."""

        operation_id = require_uuid(operation_id, "operation_id")
        self.foundation.require_ordinary_data_version(run.data_version_id, run.project_id)
        detail = {
            "applications": [self._planned_dict(item) for item in applications],
            "reference_bundle": (
                reference_bundle.to_portable_dict()
                if reference_bundle is not None
                else None
            ),
            "requirement_plan": requirement_plan.to_dict(),
            "run": self.foundation._run_dict(run),
            "target_binding": target_binding.to_dict(),
            "target_schema_json": target_schema.to_json(),
            "test_binding": test_binding.to_dict(),
        }
        intent = self.foundation._reserve_intent(
            operation_id=operation_id,
            project_id=run.project_id,
            owner_kind="MIGRATION_RUN",
            owner_id=run.migration_run_id,
            kind=MigrationOperationKind.TEST_RUN_ACTIVATE,
            request_hash=require_hash(request_hash, "request_hash"),
            expected_revision=expected_workspace_revision,
            detail=detail,
            actor=actor,
        )
        return self._continue_test_activation(
            intent,
            stored=self._stored_plan(intent.detail),
            stored_binding=TestRunSetupBinding.from_dict(
                _stored_mapping(
                    intent.detail.get("test_binding"),
                    "Test setup binding",
                )
            ),
            actor=actor,
            fault=fault,
        )

    def resume_test_activation(
        self,
        operation_id: str,
        *,
        migration_run_id: str,
        actor: Actor,
        fault: FaultInjector | None = None,
    ) -> IntegratedRunBundle:
        operation_id = require_uuid(operation_id, "operation_id")
        intent = self.foundation.get_operation_intent(operation_id)
        if (
            intent.kind is not MigrationOperationKind.TEST_RUN_ACTIVATE
            or intent.owner_kind != "MIGRATION_RUN"
            or intent.owner_id != require_uuid(migration_run_id, "migration_run_id")
            or intent.actor.issuer != actor.identity.issuer
            or intent.actor.subject_id != actor.identity.subject_id
        ):
            raise MigrationConflictError(
                "Operation identity does not belong to this Test activation"
            )
        stored = self._stored_plan(intent.detail)
        self.foundation.require_ordinary_data_version(stored[0].data_version_id, stored[0].project_id)
        return self._continue_test_activation(
            intent,
            stored=stored,
            stored_binding=TestRunSetupBinding.from_dict(
                _stored_mapping(
                    intent.detail.get("test_binding"),
                    "Test setup binding",
                )
            ),
            actor=actor,
            fault=fault,
        )

    def test_activation_operation(
        self,
        migration_run_id: str,
    ) -> MigrationOperationIntent:
        """Find the durable activation identity when a browser has restarted."""

        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            rows = self.foundation._rows(
                connection,
                "SELECT * FROM project_operation_intent WHERE owner_kind = 'MIGRATION_RUN' "
                "AND owner_id = ? AND kind = 'TEST_RUN_ACTIVATE' ORDER BY created_at",
                [migration_run_id],
            )
        if len(rows) != 1:
            raise MigrationConflictError("The saved Test activation could not be identified")
        return self.foundation._intent_from_row(rows[0])

    def _continue_test_activation(
        self,
        intent,
        *,
        stored,
        stored_binding: TestRunSetupBinding,
        actor: Actor,
        fault: FaultInjector | None,
    ) -> IntegratedRunBundle:
        if intent.state is MigrationOperationState.COMMITTED:
            return self.get_bundle(intent.owner_id)
        self.foundation._fault(fault, "INTENT_RESERVED")
        self._activate_test_registry(
            run=stored[0],
            test_binding=stored_binding,
            target_binding=stored[1],
            requirement_plan=stored[2],
            applications=stored[3],
            target_schema=stored[4],
            reference_bundle=stored[5],
            expected_workspace_revision=int(intent.expected_revision or 0),
            operation_id=intent.operation_id,
            actor=actor,
        )
        self.foundation._fault(fault, "REGISTRY_COMMITTED")
        for item in stored[3]:
            self.database.create_workspace_store(item.workspace)
        self.foundation._fault(fault, "STORES_CREATED")
        with self.database.connect(self.registry_path) as connection:
            self.foundation._set_pending_stage(
                connection,
                intent.operation_id,
                "APPLICATION_STORES_CREATED",
            )
        return self.get_bundle(stored[0].migration_run_id)

    def activate_production_run(
        self,
        *,
        run: MigrationRun,
        production_binding: ProductionRunBinding,
        target_binding: RunTargetBinding,
        requirement_plan: MigrationRunRequirementPlan,
        applications: tuple[PlannedRecipeApplication, ...],
        target_schema: MigrationRunTargetSchema,
        reference_bundle: MigrationRunReferenceBundle | None,
        expected_workspace_revision: int,
        operation_id: str,
        request_hash: str,
        actor: Actor,
        activation_inputs: Mapping[str, object] | None = None,
        fault: FaultInjector | None = None,
    ) -> IntegratedRunBundle:
        """Activate an existing setup-only run with fresh Production evidence."""

        operation_id = require_uuid(operation_id, "operation_id")
        self.foundation.require_ordinary_data_version(run.data_version_id, run.project_id)
        detail = {
            "activation_inputs": dict(activation_inputs) if activation_inputs is not None else None,
            "applications": [self._planned_dict(item) for item in applications],
            "production_binding": production_binding.to_dict(),
            "reference_bundle": (
                reference_bundle.to_portable_dict()
                if reference_bundle is not None
                else None
            ),
            "requirement_plan": requirement_plan.to_dict(),
            "run": self.foundation._run_dict(run),
            "target_binding": target_binding.to_dict(),
            "target_schema_json": target_schema.to_json(),
        }
        intent = self.foundation._reserve_intent(
            operation_id=operation_id,
            project_id=run.project_id,
            owner_kind="MIGRATION_RUN",
            owner_id=run.migration_run_id,
            kind=MigrationOperationKind.PRODUCTION_RUN_ACTIVATE,
            request_hash=require_hash(request_hash, "request_hash"),
            expected_revision=expected_workspace_revision,
            detail=detail,
            actor=actor,
        )
        stored = self._stored_plan(intent.detail)
        stored_binding = self._production_binding_from_dict(
            _stored_mapping(
                intent.detail.get("production_binding"),
                "Production setup binding",
            )
        )
        return self._continue_production_activation(
            intent,
            stored=stored,
            stored_binding=stored_binding,
            actor=actor,
            fault=fault,
        )

    def completed_production_activations(self, project_id: str) -> frozenset[str]:
        """Project setup completion in one registry query without intent payloads."""

        project_id = require_uuid(project_id, "project_id")
        with self.database.connect(self.registry_path) as connection:
            rows = connection.execute(
                "SELECT owner_id FROM project_operation_intent WHERE project_id = ? "
                "AND owner_kind = 'MIGRATION_RUN' AND kind = 'PRODUCTION_RUN_ACTIVATE' "
                "GROUP BY owner_id HAVING count(*) = 1 AND min(state) = 'COMMITTED'",
                [project_id],
            ).fetchall()
        return frozenset(str(row[0]) for row in rows)

    def production_activation_operation(
        self,
        migration_run_id: str,
    ) -> MigrationOperationIntent | None:
        """Find the sole saved Production request without opening child stores."""

        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            rows = self.foundation._rows(
                connection,
                "SELECT * FROM project_operation_intent WHERE owner_kind = 'MIGRATION_RUN' "
                "AND owner_id = ? AND kind = 'PRODUCTION_RUN_ACTIVATE' ORDER BY created_at",
                [migration_run_id],
            )
        if len(rows) > 1:
            raise MigrationConflictError("The saved Production activation could not be identified")
        return self.foundation._intent_from_row(rows[0]) if rows else None

    def resume_production_activation(
        self,
        operation_id: str,
        *,
        actor: Actor,
        fault: FaultInjector | None = None,
    ) -> IntegratedRunBundle:
        """Finish application stores and materialization after a safe retry."""

        operation_id = require_uuid(operation_id, "operation_id")
        intent = self.foundation.get_operation_intent(operation_id)
        if (
            intent.kind is not MigrationOperationKind.PRODUCTION_RUN_ACTIVATE
            or intent.owner_kind != "MIGRATION_RUN"
            or intent.actor.issuer != actor.identity.issuer
            or intent.actor.subject_id != actor.identity.subject_id
        ):
            raise MigrationConflictError(
                "Operation identity does not belong to this Production activation"
            )
        stored = self._stored_plan(intent.detail)
        self.foundation.require_ordinary_data_version(stored[0].data_version_id, stored[0].project_id)
        stored_binding = self._production_binding_from_dict(
            _stored_mapping(
                intent.detail.get("production_binding"),
                "Production setup binding",
            )
        )
        return self._continue_production_activation(
            intent,
            stored=stored,
            stored_binding=stored_binding,
            actor=actor,
            fault=fault,
        )

    def _continue_production_activation(
        self,
        intent,
        *,
        stored,
        stored_binding: ProductionRunBinding,
        actor: Actor,
        fault: FaultInjector | None,
    ) -> IntegratedRunBundle:
        """Resume the immutable activation intent without rebuilding meaning."""

        if intent.state is MigrationOperationState.COMMITTED:
            return self.get_bundle(intent.owner_id)
        self.foundation._fault(fault, "INTENT_RESERVED")
        self._activate_production_registry(
            run=stored[0],
            production_binding=stored_binding,
            target_binding=stored[1],
            requirement_plan=stored[2],
            applications=stored[3],
            target_schema=stored[4],
            reference_bundle=stored[5],
            expected_workspace_revision=int(intent.expected_revision or 0),
            operation_id=intent.operation_id,
            actor=actor,
        )
        self.foundation._fault(fault, "REGISTRY_COMMITTED")
        for item in stored[3]:
            self.database.create_workspace_store(item.workspace)
        self.foundation._fault(fault, "STORES_CREATED")
        with self.database.connect(self.registry_path) as connection:
            self.foundation._set_pending_stage(
                connection,
                intent.operation_id,
                "APPLICATION_STORES_CREATED",
            )
        return self.get_bundle(stored[0].migration_run_id)

    def commit_provisioning(self, operation_id: str) -> IntegratedRunBundle:
        """Commit an integrated run only after every compiler attempt is stored."""

        operation_id = require_uuid(operation_id, "operation_id")
        intent = self.foundation.get_operation_intent(operation_id)
        if (
            intent.kind
            not in {
                MigrationOperationKind.MIGRATION_RUN_PLAN,
                MigrationOperationKind.TEST_RUN_ACTIVATE,
                MigrationOperationKind.PRODUCTION_RUN_ACTIVATE,
            }
            or intent.owner_kind != "MIGRATION_RUN"
        ):
            raise MigrationConflictError(
                "Operation identity does not belong to integrated run planning"
            )
        if intent.state is not MigrationOperationState.COMMITTED:
            run = self.foundation.get_migration_run(intent.owner_id)
            self.foundation.require_ordinary_data_version(run.data_version_id, run.project_id)
            self.foundation._finish_pending_intent(
                operation_id,
                stage="APPLICATIONS_MATERIALIZED",
                result={"migration_run_id": intent.owner_id},
            )
        return self.get_bundle(intent.owner_id)

    def get_target_binding(self, migration_run_id: str) -> RunTargetBinding:
        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            rows = self.foundation._rows(
                connection,
                "SELECT * FROM target_binding WHERE migration_run_id = ?",
                [migration_run_id],
            )
        if not rows:
            self.foundation.get_migration_run(migration_run_id)
            raise MigrationNotFoundError("MigrationRun target binding not found")
        return self._target_from_row(rows[0])

    def get_requirement_plan(
        self,
        migration_run_id: str,
    ) -> MigrationRunRequirementPlan:
        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            rows = self.foundation._rows(
                connection,
                "SELECT * FROM migration_run_requirement_plan "
                "WHERE migration_run_id = ?",
                [migration_run_id],
            )
        if not rows:
            self.foundation.get_migration_run(migration_run_id)
            raise MigrationNotFoundError("MigrationRun requirement plan not found")
        return self._plan_from_row(rows[0])

    def get_run_target_schema(
        self,
        migration_run_id: str,
    ) -> MigrationRunTargetSchema:
        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            row = connection.execute(
                "SELECT schema_hash, schema_json FROM migration_run_target_schema "
                "WHERE migration_run_id = ?",
                [migration_run_id],
            ).fetchone()
        if row is None:
            self.foundation.get_migration_run(migration_run_id)
            raise MigrationNotFoundError("MigrationRun target schema not found")
        schema = MigrationRunTargetSchema.from_json(str(row[1]))
        if schema.content_hash != str(row[0]):
            raise MigrationConflictError("MigrationRun target schema is inconsistent")
        return schema

    def get_run_reference_bundle(
        self,
        migration_run_id: str,
    ) -> MigrationRunReferenceBundle | None:
        """Read the immutable reference evidence captured once for a run."""

        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            row = connection.execute(
                "SELECT bundle_hash, bundle_json "
                "FROM migration_run_reference_bundle "
                "WHERE migration_run_id = ?",
                [migration_run_id],
            ).fetchone()
        if row is None:
            self.foundation.get_migration_run(migration_run_id)
            return None
        bundle = MigrationRunReferenceBundle.from_dict(json.loads(str(row[1])))
        if bundle.content_hash != str(row[0]):
            raise MigrationConflictError(
                "MigrationRun reference bundle is inconsistent"
            )
        return bundle

    def get_workspace_reference_bundle(
        self,
        workspace_id: str,
    ) -> ReferenceBundle | None:
        """Project only the run references selected by one application."""

        workspace_id = require_uuid(workspace_id, "workspace_id")
        with self.database.connect(self.registry_path) as connection:
            row = connection.execute(
                """
                SELECT a.application_id, a.migration_run_id
                  FROM migration_workspace w
                  JOIN recipe_application a
                    ON a.application_id = w.recipe_application_id
                 WHERE w.workspace_id = ?
                """,
                [workspace_id],
            ).fetchone()
            if row is None:
                return None
            requirements = self.foundation._rows(
                connection,
                "SELECT * FROM recipe_application_reference_requirement "
                "WHERE application_id = ? ORDER BY name",
                [str(row[0])],
            )
        run_bundle = self.get_run_reference_bundle(str(row[1]))
        available = {
            item.name: item for item in (run_bundle.datasets if run_bundle else ())
        }
        datasets = []
        for stored in requirements:
            requirement = ReferenceRequirement(
                name=str(stored["name"]),
                content_hash=str(stored["reference_hash"]),
            )
            if content_hash(requirement.to_dict()) != str(stored["content_hash"]):
                raise MigrationConflictError(
                    "Recipe application reference requirement is inconsistent"
                )
            dataset = available.get(requirement.name)
            if dataset is None or dataset.content_hash != requirement.content_hash:
                raise MigrationConflictError(
                    "MigrationRun reference evidence does not satisfy the application"
                )
            datasets.append(dataset)
        return ReferenceBundle(
            workspace_id=workspace_id,
            datasets=tuple(
                sorted(
                    datasets,
                    key=lambda item: (item.reference_id, item.version),
                )
            ),
        )

    def is_application_workspace(self, workspace_id: str) -> bool:
        """Check the registry linkage without opening the workspace store."""

        workspace_id = require_uuid(workspace_id, "workspace_id")
        with self.database.connect(self.registry_path) as connection:
            row = connection.execute(
                "SELECT recipe_application_id FROM migration_workspace "
                "WHERE workspace_id = ?",
                [workspace_id],
            ).fetchone()
        return row is not None and row[0] is not None

    def get_workspace_target_schema(
        self,
        workspace_id: str,
    ) -> OdooSchemaCatalog | None:
        """Return only the run-level models required by this application."""

        workspace_id = require_uuid(workspace_id, "workspace_id")
        with self.database.connect(self.registry_path) as connection:
            row = connection.execute(
                """
                SELECT a.application_id, a.migration_run_id
                  FROM migration_workspace w
                  JOIN recipe_application a
                    ON a.application_id = w.recipe_application_id
                 WHERE w.workspace_id = ?
                """,
                [workspace_id],
            ).fetchone()
            if row is None:
                return None
            requirements = self.foundation._rows(
                connection,
                "SELECT * FROM recipe_application_requirement "
                "WHERE application_id = ? ORDER BY model",
                [str(row[0])],
            )
        schema = self.get_run_target_schema(str(row[1]))
        parsed_requirements = []
        for stored in requirements:
            requirement = OdooModelRequirement(
                model=str(stored["model"]),
                fields=tuple(json.loads(str(stored["fields_json"]))),
            )
            if content_hash(requirement.to_dict()) != str(stored["content_hash"]):
                raise MigrationConflictError(
                    "Recipe application Odoo requirement is inconsistent"
                )
            parsed_requirements.append(requirement)
        required_models = {item.model for item in parsed_requirements}
        models = tuple(item for item in schema.models if item.name in required_models)
        schema_fields = {
            model.name: {field.name for field in model.fields} for model in models
        }
        if len(models) != len(required_models) or any(
            not set(requirement.fields).issubset(
                schema_fields.get(requirement.model, set())
            )
            for requirement in parsed_requirements
        ):
            raise MigrationConflictError(
                "MigrationRun target evidence does not satisfy the application"
            )
        projection_hash = content_hash(
            {
                "application_id": str(row[0]),
                "requirements": [item.to_dict() for item in parsed_requirements],
                "run_schema_hash": schema.content_hash,
                "workspace_id": workspace_id,
            }
        )
        return schema.for_workspace(
            workspace_id,
            models=models,
            projection_hash=projection_hash,
        )

    def list_applications(
        self,
        migration_run_id: str,
    ) -> tuple[RunRecipeApplication, ...]:
        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            rows = self.foundation._rows(
                connection,
                "SELECT * FROM recipe_application WHERE migration_run_id = ? "
                "ORDER BY created_at, application_id",
                [migration_run_id],
            )
        return tuple(self._application_from_row(item) for item in rows)

    def list_issues(
        self,
        application_id: str,
    ) -> tuple[MigrationRunPlanIssue, ...]:
        application_id = require_uuid(application_id, "application_id")
        with self.database.connect(self.registry_path) as connection:
            rows = self.foundation._rows(
                connection,
                "SELECT * FROM recipe_application_issue "
                "WHERE application_id = ? ORDER BY ordinal",
                [application_id],
            )
            if not rows and connection.execute(
                "SELECT 1 FROM recipe_application WHERE application_id = ?",
                [application_id],
            ).fetchone() is None:
                self.foundation._raise_missing_identity(connection, application_id)
        return tuple(self._issue_from_row(item) for item in rows)

    def count_blocking_run_issues(self, migration_run_id: str, *, code: str) -> int:
        """Project only a recovery count; preserve every stored application issue."""

        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            row = connection.execute(
                """
                SELECT count(*)
                  FROM recipe_application_issue issue
                  JOIN recipe_application application
                    ON application.application_id = issue.application_id
                 WHERE application.migration_run_id = ?
                   AND issue.code = ? AND issue.level = ?
                """,
                [migration_run_id, code, MigrationRunPlanIssueLevel.BLOCKER.value],
            ).fetchone()
        if row is None:
            raise MigrationConflictError("Run issue count could not be loaded")
        return _stored_integer(row[0], "run issue count")

    def list_run_issues(
        self,
        migration_run_id: str,
    ) -> Mapping[str, tuple[MigrationRunPlanIssue, ...]]:
        """Read every application issue for one run in one registry query."""

        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        applications = self.list_applications(migration_run_id)
        by_application: dict[str, list[MigrationRunPlanIssue]] = {
            item.application_id: [] for item in applications
        }
        if not by_application:
            return {}
        with self.database.connect(self.registry_path) as connection:
            rows = self.foundation._rows(
                connection,
                """
                SELECT issue.*
                  FROM recipe_application_issue issue
                  JOIN recipe_application application
                    ON application.application_id = issue.application_id
                 WHERE application.migration_run_id = ?
                 ORDER BY issue.application_id, issue.ordinal
                """,
                [migration_run_id],
            )
        for row in rows:
            by_application[str(row["application_id"])].append(
                self._issue_from_row(row)
            )
        return {
            application_id: tuple(issues)
            for application_id, issues in by_application.items()
        }

    def application_dataset_ids(self, application_id: str) -> tuple[str, ...]:
        """Read the selected DataVersion datasets from the workspace store."""

        application = self.get_application(application_id)
        workspace = self.foundation.get_migration_workspace(application.workspace_id)
        projection = self.foundation.get_workspace_source_projection(
            workspace.workspace_id
        )
        if projection is None:
            return ()
        return tuple(item.dataset_id for item in projection.datasets)

    def get_application(self, application_id: str) -> RunRecipeApplication:
        application_id = require_uuid(application_id, "application_id")
        with self.database.connect(self.registry_path) as connection:
            rows = self.foundation._rows(
                connection,
                "SELECT * FROM recipe_application WHERE application_id = ?",
                [application_id],
            )
            if not rows:
                self.foundation._raise_missing_identity(connection, application_id)
        return self._application_from_row(rows[0])

    def save_application_materialization(
        self,
        application_id: str,
        *,
        expected_evidence_hash: str,
        status: RecipeApplicationStatus,
        issues: tuple[MigrationRunPlanIssue, ...],
        mapping_id: str | None,
        mapping_content_hash: str | None,
        evidence_hash: str,
        actor: Actor,
    ) -> RunRecipeApplication:
        """Save one compiler result without touching another application."""

        application_id = require_uuid(application_id, "application_id")
        expected_evidence_hash = require_hash(
            expected_evidence_hash,
            "expected_evidence_hash",
        )
        evidence_hash = require_hash(evidence_hash, "evidence_hash")
        issue_hash = content_hash([item.to_dict() for item in issues])
        now = utc_now()
        with self.database.connect(self.registry_path) as connection:
            connection.begin()
            try:
                row = connection.execute(
                    "SELECT project_id FROM recipe_application "
                    "WHERE application_id = ? AND evidence_hash = ?",
                    [application_id, expected_evidence_hash],
                ).fetchone()
                if row is None:
                    current = connection.execute(
                        "SELECT evidence_hash FROM recipe_application "
                        "WHERE application_id = ?",
                        [application_id],
                    ).fetchone()
                    if current == (evidence_hash,):
                        connection.rollback()
                        return self.get_application(application_id)
                    if current is None:
                        self.foundation._raise_missing_identity(
                            connection,
                            application_id,
                        )
                    raise MigrationConflictError(
                        "RecipeApplication changed before materialization"
                    )
                connection.execute(
                    """
                    UPDATE recipe_application
                       SET status = ?, issue_hash = ?, mapping_id = ?,
                           mapping_content_hash = ?, evidence_hash = ?,
                           updated_at = ?
                     WHERE application_id = ?
                    """,
                    [
                        RecipeApplicationStatus(status).value,
                        issue_hash,
                        mapping_id,
                        mapping_content_hash,
                        evidence_hash,
                        now.isoformat(),
                        application_id,
                    ],
                )
                connection.execute(
                    "DELETE FROM recipe_application_issue "
                    "WHERE application_id = ?",
                    [application_id],
                )
                self._insert_issues(connection, application_id, issues)
                self.foundation._insert_event(
                    connection,
                    project_id=str(row[0]),
                    aggregate_kind="RECIPE_APPLICATION",
                    aggregate_id=application_id,
                    aggregate_revision=1,
                    event_type="RECIPE_APPLICATION_MATERIALIZED",
                    detail={
                        "evidence_hash": evidence_hash,
                        "mapping_content_hash": mapping_content_hash,
                        "status": RecipeApplicationStatus(status).value,
                    },
                    actor=actor,
                    occurred_at=now,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_application(application_id)

    def transition_application_status(
        self,
        application_id: str,
        *,
        expected_statuses: tuple[RecipeApplicationStatus, ...],
        status: RecipeApplicationStatus,
        actor: Actor,
        expected_mapping_content_hash: str | None = None,
    ) -> RunRecipeApplication:
        """Advance one run summary without opening its application workspace.

        Preparation, comparison, execution, and reconciliation keep their
        detailed evidence in the isolated workspace. This registry transition
        records only the coarse run-owned progress needed to order several
        Recipe applications safely.
        """

        application_id = require_uuid(application_id, "application_id")
        target = RecipeApplicationStatus(status)
        expected = tuple(
            sorted(
                {RecipeApplicationStatus(item) for item in expected_statuses},
                key=lambda item: item.value,
            )
        )
        if not expected:
            raise ValueError("Expected at least one Recipe application status")
        now = utc_now()
        with self.database.connect(self.registry_path) as connection:
            connection.begin()
            try:
                row = connection.execute(
                    "SELECT project_id, status, mapping_content_hash FROM recipe_application "
                    "WHERE application_id = ?",
                    [application_id],
                ).fetchone()
                if row is None:
                    self.foundation._raise_missing_identity(connection, application_id)
                current = RecipeApplicationStatus(str(row[1]))
                if expected_mapping_content_hash is not None and row[2] != expected_mapping_content_hash:
                    raise MigrationConflictError("Recipe application mapping changed before this progress update")
                if current is target:
                    connection.rollback()
                    return self.get_application(application_id)
                if current not in expected:
                    raise MigrationConflictError(
                        "Recipe application progress changed before this update"
                    )
                connection.execute(
                    "UPDATE recipe_application SET status = ?, updated_at = ? "
                    "WHERE application_id = ?",
                    [target.value, now.isoformat(), application_id],
                )
                self.foundation._insert_event(
                    connection,
                    project_id=str(row[0]),
                    aggregate_kind="RECIPE_APPLICATION",
                    aggregate_id=application_id,
                    aggregate_revision=1,
                    event_type="RECIPE_APPLICATION_PROGRESS_CHANGED",
                    detail={
                        "from_status": current.value,
                        "to_status": target.value,
                    },
                    actor=actor,
                    occurred_at=now,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_application(application_id)

    def progress(self, migration_run_id: str) -> IntegratedRunProgress:
        plan = self.get_requirement_plan(migration_run_id)
        applications = self.list_applications(migration_run_id)
        counts = {status: 0 for status in RecipeApplicationStatus}
        by_recipe = {}
        for application in applications:
            counts[application.status] += 1
            by_recipe[application.recipe_id] = application
        next_application_id = next(
            (
                by_recipe[recipe_id].application_id
                for recipe_id in plan.application_order
                if by_recipe[recipe_id].status
                not in {
                    RecipeApplicationStatus.RECONCILED,
                    RecipeApplicationStatus.QUALIFIED,
                }
            ),
            None,
        )
        return IntegratedRunProgress(
            migration_run_id=migration_run_id,
            total_applications=len(applications),
            status_counts={key: value for key, value in counts.items() if value},
            next_application_id=next_application_id,
        )

    def get_bundle(self, migration_run_id: str) -> IntegratedRunBundle:
        run = self.foundation.get_migration_run(migration_run_id)
        return IntegratedRunBundle(
            run=run,
            target_binding=self.get_target_binding(migration_run_id),
            requirement_plan=self.get_requirement_plan(migration_run_id),
            applications=self.list_applications(migration_run_id),
            workspaces=self.foundation.list_migration_workspaces(migration_run_id),
        )

    def _insert_registry(
        self,
        *,
        run: MigrationRun,
        target_binding: RunTargetBinding,
        requirement_plan: MigrationRunRequirementPlan,
        applications: tuple[PlannedRecipeApplication, ...],
        target_schema: MigrationRunTargetSchema,
        reference_bundle: MigrationRunReferenceBundle | None,
        expected_workspace_revision: int,
        operation_id: str,
        actor: Actor,
    ) -> None:
        with self.database.connect(self.registry_path) as connection:
            connection.begin()
            try:
                existing = connection.execute(
                    "SELECT migration_run_id FROM migration_run "
                    "WHERE migration_run_id = ?",
                    [run.migration_run_id],
                ).fetchone()
                if existing is None:
                    self.foundation._assert_workspace_revision(
                        connection,
                        run.project_id,
                        expected_workspace_revision,
                    )
                    self._validate_context(
                        connection,
                        run,
                        target_binding,
                        requirement_plan,
                        applications,
                        target_schema,
                        reference_bundle,
                    )
                    identities = (
                        run.migration_run_id,
                        target_binding.target_binding_id,
                        *(item.application.application_id for item in applications),
                        *(item.workspace.workspace_id for item in applications),
                    )
                    for identity in identities:
                        self.foundation._assert_identity_available(connection, identity)
                    connection.execute(
                        "INSERT INTO migration_run_identity VALUES (?)",
                        [run.migration_run_id],
                    )
                    connection.execute(
                        "INSERT INTO migration_run VALUES "
                        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        self.foundation._run_values(run),
                    )
                    self._insert_planning_rows(
                        connection,
                        run=run,
                        target_binding=target_binding,
                        requirement_plan=requirement_plan,
                        applications=applications,
                        target_schema=target_schema,
                        reference_bundle=reference_bundle,
                    )
                    next_workspace_revision = self.foundation._advance_project(
                        connection,
                        run.project_id,
                        expected_workspace_revision,
                        run.updated_at,
                    )
                    self.foundation._insert_event(
                        connection,
                        project_id=run.project_id,
                        aggregate_kind="MIGRATION_RUN",
                        aggregate_id=run.migration_run_id,
                        aggregate_revision=run.optimistic_revision,
                        event_type="INTEGRATED_TEST_RUN_PLANNED",
                        detail={
                            "application_count": len(applications),
                            "project_revision": next_workspace_revision,
                            "requirement_plan_hash": requirement_plan.content_hash,
                        },
                        actor=actor,
                        occurred_at=run.created_at,
                    )
                    for item in applications:
                        self.foundation._insert_event(
                            connection,
                            project_id=run.project_id,
                            aggregate_kind="RECIPE_APPLICATION",
                            aggregate_id=item.application.application_id,
                            aggregate_revision=1,
                            event_type="RECIPE_APPLICATION_CREATED",
                            detail={
                                "recipe_id": item.application.recipe_id,
                                "recipe_revision": item.application.recipe_revision,
                                "workspace_id": item.workspace.workspace_id,
                            },
                            actor=actor,
                            occurred_at=item.application.created_at,
                        )
                self.foundation._set_pending_stage(
                    connection,
                    operation_id,
                    "REGISTRY_COMMITTED",
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def _validate_context(
        self,
        connection,
        run: MigrationRun,
        target_binding: RunTargetBinding,
        requirement_plan: MigrationRunRequirementPlan,
        applications: tuple[PlannedRecipeApplication, ...],
        target_schema: MigrationRunTargetSchema,
        reference_bundle: MigrationRunReferenceBundle | None,
    ) -> None:
        data_version = connection.execute(
            """SELECT project_id, purpose, state, EXISTS(
                   SELECT 1 FROM saved_odoo_version_retirement t
                   WHERE t.data_version_id = d.data_version_id
               ) FROM data_version d WHERE data_version_id = ?""",
            [run.data_version_id],
        ).fetchone()
        expected_purpose = run.purpose.value
        if (
            expected_purpose not in {"TEST", "PRODUCTION"}
            or data_version is None
            or tuple(data_version[:3]) != (run.project_id, expected_purpose, "FROZEN")
        ):
            raise MigrationConflictError(
                "Integrated planning requires one frozen matching DataVersion"
            )
        if bool(data_version[3]):
            raise SavedOdooVersionRetiredError()
        if target_binding.environment != expected_purpose:
            raise MigrationConflictError(
                "Run purpose and target environment do not match"
            )
        if (
            run.target_binding_id != target_binding.target_binding_id
            or target_binding.project_id != run.project_id
            or target_binding.migration_run_id != run.migration_run_id
            or requirement_plan.migration_run_id != run.migration_run_id
            or requirement_plan.target_binding_id != target_binding.target_binding_id
            or requirement_plan.data_version_id != run.data_version_id
        ):
            raise MigrationConflictError("Integrated run identities do not match")
        if (
            target_schema.content_hash != target_binding.schema_dependency_hash
            or target_schema.connection_target_hash
            != target_binding.connection_target_hash
        ):
            raise MigrationConflictError(
                "Target binding does not match the captured run schema"
            )
        reference_hashes = tuple(
            sorted(
                item.content_hash
                for item in (reference_bundle.datasets if reference_bundle else ())
            )
        )
        if reference_hashes != target_binding.reference_snapshot_hashes:
            raise MigrationConflictError(
                "Target binding does not match the captured run references"
            )
        selected = {
            (item.recipe_id, item.recipe_revision): item.semantic_hash
            for item in requirement_plan.selected_revisions
        }
        if len(applications) != len(selected):
            raise MigrationConflictError(
                "Every selected Recipe revision needs one application"
            )
        application_references = {
            (requirement.name, requirement.content_hash)
            for item in applications
            for requirement in item.reference_requirements
        }
        plan_references = {
            (requirement.name, requirement.content_hash)
            for requirement in requirement_plan.reference_requirements
        }
        if application_references != plan_references:
            raise MigrationConflictError(
                "Application references do not match the run requirement plan"
            )
        for item in applications:
            application = item.application
            workspace = item.workspace
            expected_hash = selected.get(
                (application.recipe_id, application.recipe_revision)
            )
            recipe = connection.execute(
                """
                SELECT r.project_id, rr.semantic_hash
                  FROM recipe r
                  JOIN recipe_revision rr ON rr.recipe_id = r.recipe_id
                 WHERE r.recipe_id = ? AND rr.version = ?
                """,
                [application.recipe_id, application.recipe_revision],
            ).fetchone()
            if recipe != (run.project_id, expected_hash):
                raise MigrationConflictError(
                    "Selected Recipe revision does not belong to this Project"
                )
            if expected_hash != application.recipe_semantic_hash:
                raise MigrationConflictError(
                    "RecipeApplication semantic identity changed"
                )
            if (
                application.project_id,
                application.migration_run_id,
                application.data_version_id,
                application.workspace_id,
                application.target_binding_id,
            ) != (
                run.project_id,
                run.migration_run_id,
                run.data_version_id,
                workspace.workspace_id,
                target_binding.target_binding_id,
            ):
                raise MigrationConflictError(
                    "RecipeApplication does not match its run context"
                )
            if (
                workspace.project_id,
                workspace.migration_run_id,
                workspace.data_version_id,
                workspace.recipe_application_id,
            ) != (
                run.project_id,
                run.migration_run_id,
                run.data_version_id,
                application.application_id,
            ):
                raise MigrationConflictError(
                    "MigrationWorkspace does not match its RecipeApplication"
                )

    def _activate_test_registry(
        self,
        *,
        run: MigrationRun,
        test_binding: TestRunSetupBinding,
        target_binding: RunTargetBinding,
        requirement_plan: MigrationRunRequirementPlan,
        applications: tuple[PlannedRecipeApplication, ...],
        target_schema: MigrationRunTargetSchema,
        reference_bundle: MigrationRunReferenceBundle | None,
        expected_workspace_revision: int,
        operation_id: str,
        actor: Actor,
    ) -> None:
        if test_binding.activated_at is None:
            raise MigrationConflictError(
                "Activated Test setup binding is missing its activation time"
            )
        with self.database.connect(self.registry_path) as connection:
            connection.begin()
            try:
                current_target = connection.execute(
                    "SELECT target_binding_id FROM migration_run "
                    "WHERE migration_run_id = ?",
                    [run.migration_run_id],
                ).fetchone()
                if current_target == (target_binding.target_binding_id,):
                    self.foundation._set_pending_stage(
                        connection,
                        operation_id,
                        "REGISTRY_COMMITTED",
                    )
                    connection.commit()
                    return
                self.foundation._assert_workspace_revision(
                    connection,
                    run.project_id,
                    expected_workspace_revision,
                )
                current_run = connection.execute(
                    "SELECT project_id, data_version_id, purpose, state, "
                    "target_binding_id, cutover_selection_id, optimistic_revision "
                    "FROM migration_run WHERE migration_run_id = ?",
                    [run.migration_run_id],
                ).fetchone()
                if current_run != (
                    run.project_id,
                    run.data_version_id,
                    "TEST",
                    "DRAFT",
                    None,
                    None,
                    run.optimistic_revision - 1,
                ):
                    raise MigrationConflictError(
                        "Test run changed before activation"
                    )
                setup = connection.execute(
                    "SELECT project_id, data_version_id, setup_workspace_id, "
                    "state, target_binding_id FROM test_run_setup_binding "
                    "WHERE migration_run_id = ?",
                    [run.migration_run_id],
                ).fetchone()
                if setup != (
                    test_binding.project_id,
                    test_binding.data_version_id,
                    test_binding.setup_workspace_id,
                    "SETUP",
                    None,
                ):
                    raise MigrationConflictError(
                        "Test setup binding changed before activation"
                    )
                self._validate_context(
                    connection,
                    run,
                    target_binding,
                    requirement_plan,
                    applications,
                    target_schema,
                    reference_bundle,
                )
                for identity in (
                    target_binding.target_binding_id,
                    *(item.application.application_id for item in applications),
                    *(item.workspace.workspace_id for item in applications),
                ):
                    self.foundation._assert_identity_available(connection, identity)
                connection.execute(
                    "UPDATE migration_run SET state = ?, target_binding_id = ?, "
                    "optimistic_revision = ?, updated_at = ? "
                    "WHERE migration_run_id = ?",
                    [
                        run.state.value,
                        target_binding.target_binding_id,
                        run.optimistic_revision,
                        run.updated_at.isoformat(),
                        run.migration_run_id,
                    ],
                )
                self._insert_planning_rows(
                    connection,
                    run=run,
                    target_binding=target_binding,
                    requirement_plan=requirement_plan,
                    applications=applications,
                    target_schema=target_schema,
                    reference_bundle=reference_bundle,
                )
                connection.execute(
                    "UPDATE test_run_setup_binding SET state = ?, "
                    "target_binding_id = ?, content_hash = ?, activated_at = ? "
                    "WHERE migration_run_id = ?",
                    [
                        test_binding.state.value,
                        test_binding.target_binding_id,
                        test_binding.content_hash,
                        test_binding.activated_at.isoformat(),
                        test_binding.migration_run_id,
                    ],
                )
                project_revision = self.foundation._advance_project(
                    connection,
                    run.project_id,
                    expected_workspace_revision,
                    run.updated_at,
                )
                self.foundation._insert_event(
                    connection,
                    project_id=run.project_id,
                    aggregate_kind="MIGRATION_RUN",
                    aggregate_id=run.migration_run_id,
                    aggregate_revision=run.optimistic_revision,
                    event_type="TEST_RUN_ACTIVATED",
                    detail={
                        "application_count": len(applications),
                        "project_revision": project_revision,
                        "requirement_plan_hash": requirement_plan.content_hash,
                    },
                    actor=actor,
                    occurred_at=run.updated_at,
                )
                for item in applications:
                    self.foundation._insert_event(
                        connection,
                        project_id=run.project_id,
                        aggregate_kind="RECIPE_APPLICATION",
                        aggregate_id=item.application.application_id,
                        aggregate_revision=1,
                        event_type="TEST_RECIPE_APPLICATION_CREATED",
                        detail={
                            "recipe_id": item.application.recipe_id,
                            "recipe_revision": item.application.recipe_revision,
                            "workspace_id": item.workspace.workspace_id,
                        },
                        actor=actor,
                        occurred_at=item.application.created_at,
                    )
                self.foundation._set_pending_stage(
                    connection,
                    operation_id,
                    "REGISTRY_COMMITTED",
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def _activate_production_registry(
        self,
        *,
        run: MigrationRun,
        production_binding: ProductionRunBinding,
        target_binding: RunTargetBinding,
        requirement_plan: MigrationRunRequirementPlan,
        applications: tuple[PlannedRecipeApplication, ...],
        target_schema: MigrationRunTargetSchema,
        reference_bundle: MigrationRunReferenceBundle | None,
        expected_workspace_revision: int,
        operation_id: str,
        actor: Actor,
    ) -> None:
        if production_binding.activated_at is None:
            raise MigrationConflictError(
                "Activated Production binding is missing its activation time"
            )
        with self.database.connect(self.registry_path) as connection:
            connection.begin()
            try:
                current_target = connection.execute(
                    "SELECT target_binding_id FROM migration_run "
                    "WHERE migration_run_id = ?",
                    [run.migration_run_id],
                ).fetchone()
                if current_target == (target_binding.target_binding_id,):
                    self.foundation._set_pending_stage(
                        connection,
                        operation_id,
                        "REGISTRY_COMMITTED",
                    )
                    connection.commit()
                    return
                self.foundation._assert_workspace_revision(
                    connection,
                    run.project_id,
                    expected_workspace_revision,
                )
                current_run = connection.execute(
                    "SELECT project_id, data_version_id, purpose, state, "
                    "target_binding_id, cutover_selection_id, optimistic_revision "
                    "FROM migration_run WHERE migration_run_id = ?",
                    [run.migration_run_id],
                ).fetchone()
                if current_run != (
                    run.project_id,
                    run.data_version_id,
                    "PRODUCTION",
                    "DRAFT",
                    None,
                    production_binding.cutover_selection_id,
                    run.optimistic_revision - 1,
                ):
                    raise MigrationConflictError(
                        "Production run changed before activation"
                    )
                setup = connection.execute(
                    "SELECT project_id, data_version_id, setup_workspace_id, "
                    "cutover_selection_id, qualification_id, cutover_plan_id, "
                    "cutover_plan_revision, plan_content_hash, state "
                    "FROM production_run_binding WHERE migration_run_id = ?",
                    [run.migration_run_id],
                ).fetchone()
                if setup != (
                    production_binding.project_id,
                    production_binding.data_version_id,
                    production_binding.setup_workspace_id,
                    production_binding.cutover_selection_id,
                    production_binding.qualification_id,
                    production_binding.cutover_plan_id,
                    production_binding.cutover_plan_revision,
                    production_binding.plan_content_hash,
                    "SETUP",
                ):
                    raise MigrationConflictError(
                        "Production setup binding changed before activation"
                    )
                self._validate_context(
                    connection,
                    run,
                    target_binding,
                    requirement_plan,
                    applications,
                    target_schema,
                    reference_bundle,
                )
                for identity in (
                    target_binding.target_binding_id,
                    *(item.application.application_id for item in applications),
                    *(item.workspace.workspace_id for item in applications),
                ):
                    self.foundation._assert_identity_available(connection, identity)
                connection.execute(
                    "UPDATE migration_run SET state = ?, target_binding_id = ?, "
                    "optimistic_revision = ?, updated_at = ? "
                    "WHERE migration_run_id = ?",
                    [
                        run.state.value,
                        target_binding.target_binding_id,
                        run.optimistic_revision,
                        run.updated_at.isoformat(),
                        run.migration_run_id,
                    ],
                )
                self._insert_planning_rows(
                    connection,
                    run=run,
                    target_binding=target_binding,
                    requirement_plan=requirement_plan,
                    applications=applications,
                    target_schema=target_schema,
                    reference_bundle=reference_bundle,
                )
                values = [
                    production_binding.state.value,
                    production_binding.target_binding_id,
                    production_binding.read_credential_generation,
                    production_binding.write_credential_generation,
                    production_binding.write_principal_hash,
                    production_binding.write_permission_hash,
                    production_binding.write_context_hash,
                    production_binding.parameter_values_hash,
                    production_binding.control_values_hash,
                    production_binding.activation_evidence_hash,
                    production_binding.content_hash,
                    production_binding.activated_at.isoformat(),
                    production_binding.contract_version,
                    production_binding.migration_run_id,
                ]
                connection.execute(
                    "UPDATE production_run_binding SET state = ?, "
                    "target_binding_id = ?, read_credential_generation = ?, "
                    "write_credential_generation = ?, write_principal_hash = ?, "
                    "write_permission_hash = ?, write_context_hash = ?, "
                    "parameter_values_hash = ?, control_values_hash = ?, "
                    "activation_evidence_hash = ?, content_hash = ?, "
                    "activated_at = ?, contract_version = ? "
                    "WHERE migration_run_id = ?",
                    values,
                )
                project_revision = self.foundation._advance_project(
                    connection,
                    run.project_id,
                    expected_workspace_revision,
                    run.updated_at,
                )
                self.foundation._insert_event(
                    connection,
                    project_id=run.project_id,
                    aggregate_kind="MIGRATION_RUN",
                    aggregate_id=run.migration_run_id,
                    aggregate_revision=run.optimistic_revision,
                    event_type="PRODUCTION_RUN_ACTIVATED",
                    detail={
                        "application_count": len(applications),
                        "cutover_selection_id": production_binding.cutover_selection_id,
                        "project_revision": project_revision,
                        "requirement_plan_hash": requirement_plan.content_hash,
                    },
                    actor=actor,
                    occurred_at=run.updated_at,
                )
                for item in applications:
                    self.foundation._insert_event(
                        connection,
                        project_id=run.project_id,
                        aggregate_kind="RECIPE_APPLICATION",
                        aggregate_id=item.application.application_id,
                        aggregate_revision=1,
                        event_type="PRODUCTION_RECIPE_APPLICATION_CREATED",
                        detail={
                            "recipe_id": item.application.recipe_id,
                            "recipe_revision": item.application.recipe_revision,
                            "workspace_id": item.workspace.workspace_id,
                        },
                        actor=actor,
                        occurred_at=item.application.created_at,
                    )
                self.foundation._set_pending_stage(
                    connection,
                    operation_id,
                    "REGISTRY_COMMITTED",
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def _insert_planning_rows(
        self,
        connection,
        *,
        run: MigrationRun,
        target_binding: RunTargetBinding,
        requirement_plan: MigrationRunRequirementPlan,
        applications: tuple[PlannedRecipeApplication, ...],
        target_schema: MigrationRunTargetSchema,
        reference_bundle: MigrationRunReferenceBundle | None,
    ) -> None:
        """Insert one run-level capture and bounded application projections."""

        connection.execute(
            "INSERT INTO target_binding VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._target_values(target_binding),
        )
        connection.execute(
            "INSERT INTO migration_run_requirement_plan VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._plan_values(requirement_plan),
        )
        connection.execute(
            "INSERT INTO migration_run_target_schema VALUES (?, ?, ?, ?, ?, ?)",
            [
                run.migration_run_id,
                target_binding.target_binding_id,
                requirement_plan.content_hash,
                target_schema.content_hash,
                target_schema.to_json(),
                target_schema.captured_at.isoformat(),
            ],
        )
        if reference_bundle is not None:
            connection.execute(
                "INSERT INTO migration_run_reference_bundle VALUES (?, ?, ?, ?)",
                [
                    run.migration_run_id,
                    target_binding.target_binding_id,
                    reference_bundle.content_hash,
                    canonical_json(reference_bundle.to_portable_dict()),
                ],
            )
        for item in applications:
            connection.execute(
                "INSERT INTO recipe_application_identity VALUES (?)",
                [item.application.application_id],
            )
        for item in applications:
            connection.execute(
                "INSERT INTO migration_workspace_identity VALUES (?)",
                [item.workspace.workspace_id],
            )
            connection.execute(
                "INSERT INTO migration_workspace VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                self.foundation._workspace_values(item.workspace),
            )
            connection.execute(
                "INSERT INTO recipe_application VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                self._application_values(item.application),
            )
            self._insert_issues(
                connection,
                item.application.application_id,
                item.issues,
            )
            if item.requirements:
                connection.executemany(
                    "INSERT INTO recipe_application_requirement VALUES (?, ?, ?, ?)",
                    [
                        [
                            item.application.application_id,
                            requirement.model,
                            canonical_json(list(requirement.fields)),
                            content_hash(requirement.to_dict()),
                        ]
                        for requirement in item.requirements
                    ],
                )
            if item.reference_requirements:
                connection.executemany(
                    "INSERT INTO recipe_application_reference_requirement "
                    "VALUES (?, ?, ?, ?)",
                    [
                        [
                            item.application.application_id,
                            requirement.name,
                            requirement.content_hash,
                            content_hash(requirement.to_dict()),
                        ]
                        for requirement in item.reference_requirements
                    ],
                )

    def _planned_dict(self, value: PlannedRecipeApplication) -> dict[str, object]:
        return self._operation_payloads.planned_dict(value)

    def _stored_plan(self, detail: Mapping[str, object]):
        return self._operation_payloads.stored_plan(detail)

    @staticmethod
    def _target_values(value: RunTargetBinding) -> list[object]:
        return [
            value.target_binding_id,
            value.project_id,
            value.migration_run_id,
            value.environment,
            value.connection_target_hash,
            value.credential_role,
            value.credential_generation,
            value.principal_hash,
            value.permission_hash,
            value.context_hash,
            value.schema_dependency_hash,
            canonical_json(list(value.reference_snapshot_hashes)),
            value.content_hash,
            value.created_at.isoformat(),
        ]

    @staticmethod
    def _target_from_dict(value: Mapping[str, object]) -> RunTargetBinding:
        result = RunTargetBinding(
            target_binding_id=_stored_text(
                value.get("target_binding_id"),
                "TargetBinding identifier",
            ),
            project_id=_stored_text(value.get("project_id"), "TargetBinding Project"),
            migration_run_id=_stored_text(
                value.get("migration_run_id"),
                "TargetBinding MigrationRun",
            ),
            environment=_stored_text(
                value.get("environment"),
                "TargetBinding environment",
            ),
            connection_target_hash=_stored_text(
                value.get("connection_target_hash"),
                "TargetBinding connection hash",
            ),
            credential_role=_stored_text(
                value.get("credential_role"),
                "TargetBinding credential role",
            ),
            credential_generation=_stored_text(
                value.get("credential_generation"),
                "TargetBinding credential generation",
            ),
            principal_hash=_stored_text(
                value.get("principal_hash"),
                "TargetBinding principal hash",
            ),
            permission_hash=_stored_text(
                value.get("permission_hash"),
                "TargetBinding permission hash",
            ),
            context_hash=_stored_text(
                value.get("context_hash"),
                "TargetBinding context hash",
            ),
            schema_dependency_hash=_stored_text(
                value.get("schema_dependency_hash"),
                "TargetBinding schema dependency hash",
            ),
            reference_snapshot_hashes=_stored_texts(
                value.get("reference_snapshot_hashes"),
                "TargetBinding reference snapshot hashes",
            ),
            created_at=_stored_datetime(
                value.get("created_at"),
                "TargetBinding creation time",
            ),
        )
        if value.get("content_hash") != result.content_hash:
            raise MigrationConflictError("Stored TargetBinding hash is invalid")
        return result

    @classmethod
    def _target_from_row(cls, value: Mapping[str, object]) -> RunTargetBinding:
        return cls._target_from_dict(
            {
                **dict(value),
                "reference_snapshot_hashes": json.loads(
                    str(value["reference_snapshot_hashes_json"])
                ),
            }
        )

    @staticmethod
    def _plan_values(value: MigrationRunRequirementPlan) -> list[object]:
        return [
            value.migration_run_id,
            value.project_id,
            value.data_version_id,
            value.target_binding_id,
            value.contract_version,
            canonical_json([item.to_dict() for item in value.selected_revisions]),
            canonical_json([item.to_dict() for item in value.dependencies]),
            canonical_json([item.to_dict() for item in value.model_requirements]),
            canonical_json(
                [item.to_dict() for item in value.reference_requirements]
            ),
            canonical_json(list(value.application_order)),
            value.content_hash,
            value.created_at.isoformat(),
        ]

    @staticmethod
    def _plan_from_dict(value: Mapping[str, object]) -> MigrationRunRequirementPlan:
        result = MigrationRunRequirementPlan(
            migration_run_id=_stored_text(
                value.get("migration_run_id"),
                "requirement plan MigrationRun",
            ),
            project_id=_stored_text(
                value.get("project_id"),
                "requirement plan Project",
            ),
            data_version_id=_stored_text(
                value.get("data_version_id"),
                "requirement plan DataVersion",
            ),
            target_binding_id=_stored_text(
                value.get("target_binding_id"),
                "requirement plan TargetBinding",
            ),
            selected_revisions=tuple(
                RecipeRevisionSelection(
                    recipe_id=_stored_text(
                        item.get("recipe_id"),
                        "selected Recipe identifier",
                    ),
                    recipe_revision=_stored_integer(
                        item.get("recipe_revision"),
                        "selected Recipe revision",
                    ),
                    semantic_hash=_stored_text(
                        item.get("semantic_hash"),
                        "selected Recipe semantic hash",
                    ),
                )
                for item in _stored_mappings(
                    value.get("selected_revisions"),
                    "selected Recipe revisions",
                )
            ),
            dependencies=tuple(
                RecipeDependency(
                    before_recipe_id=_stored_text(
                        item.get("before_recipe_id"),
                        "dependency predecessor",
                    ),
                    after_recipe_id=_stored_text(
                        item.get("after_recipe_id"),
                        "dependency successor",
                    ),
                    kind=_stored_text(item.get("kind"), "dependency kind"),
                    reason=_stored_text(item.get("reason"), "dependency reason"),
                )
                for item in _stored_mappings(
                    value.get("dependencies"),
                    "Recipe dependencies",
                )
            ),
            model_requirements=tuple(
                OdooModelRequirement(
                    model=_stored_text(item.get("model"), "required Odoo model"),
                    fields=_stored_texts(
                        item.get("fields"),
                        "required Odoo fields",
                    ),
                )
                for item in _stored_mappings(
                    value.get("model_requirements"),
                    "Odoo model requirements",
                )
            ),
            reference_requirements=tuple(
                ReferenceRequirement(
                    name=_stored_text(item.get("name"), "reference name"),
                    content_hash=_stored_text(
                        item.get("content_hash"),
                        "reference content hash",
                    ),
                )
                for item in _stored_mappings(
                    value.get("reference_requirements"),
                    "reference requirements",
                )
            ),
            application_order=_stored_texts(
                value.get("application_order"),
                "application order",
            ),
            created_at=_stored_datetime(
                value.get("created_at"),
                "requirement plan creation time",
            ),
            contract_version=_stored_integer(
                value.get("contract_version"),
                "requirement plan contract version",
            ),
        )
        if value.get("content_hash") != result.content_hash:
            raise MigrationConflictError("Stored run requirement plan is invalid")
        return result

    @classmethod
    def _plan_from_row(cls, value: Mapping[str, object]) -> MigrationRunRequirementPlan:
        return cls._plan_from_dict(
            {
                **dict(value),
                "application_order": json.loads(str(value["application_order_json"])),
                "dependencies": json.loads(str(value["dependencies_json"])),
                "model_requirements": json.loads(
                    str(value["model_requirements_json"])
                ),
                "reference_requirements": json.loads(
                    str(value["reference_requirements_json"])
                ),
                "selected_revisions": json.loads(
                    str(value["selected_revisions_json"])
                ),
            }
        )

    @staticmethod
    def _application_values(value: RunRecipeApplication) -> list[object]:
        return [
            value.application_id,
            value.project_id,
            value.migration_run_id,
            value.data_version_id,
            value.workspace_id,
            value.recipe_id,
            value.recipe_revision,
            value.recipe_semantic_hash,
            value.target_binding_id,
            value.physical_binding_hash,
            value.parameter_values_hash,
            value.status.value,
            value.issue_hash,
            value.mapping_id,
            value.mapping_content_hash,
            value.evidence_hash,
            value.created_at.isoformat(),
            value.updated_at.isoformat(),
        ]

    @staticmethod
    def _application_dict(value: RunRecipeApplication) -> dict[str, object]:
        return {
            "application_id": value.application_id,
            "created_at": value.created_at.isoformat(),
            "data_version_id": value.data_version_id,
            "evidence_hash": value.evidence_hash,
            "issue_hash": value.issue_hash,
            "mapping_content_hash": value.mapping_content_hash,
            "mapping_id": value.mapping_id,
            "migration_run_id": value.migration_run_id,
            "parameter_values_hash": value.parameter_values_hash,
            "physical_binding_hash": value.physical_binding_hash,
            "project_id": value.project_id,
            "recipe_id": value.recipe_id,
            "recipe_revision": value.recipe_revision,
            "recipe_semantic_hash": value.recipe_semantic_hash,
            "status": value.status.value,
            "target_binding_id": value.target_binding_id,
            "updated_at": value.updated_at.isoformat(),
            "workspace_id": value.workspace_id,
        }

    @staticmethod
    def _application_from_dict(value: Mapping[str, object]) -> RunRecipeApplication:
        return RunRecipeApplication(
            application_id=_stored_text(
                value.get("application_id"),
                "RecipeApplication identifier",
            ),
            project_id=_stored_text(
                value.get("project_id"),
                "RecipeApplication Project",
            ),
            migration_run_id=_stored_text(
                value.get("migration_run_id"),
                "RecipeApplication MigrationRun",
            ),
            data_version_id=_stored_text(
                value.get("data_version_id"),
                "RecipeApplication DataVersion",
            ),
            workspace_id=_stored_text(
                value.get("workspace_id"),
                "RecipeApplication workspace",
            ),
            recipe_id=_stored_text(
                value.get("recipe_id"),
                "RecipeApplication Recipe",
            ),
            recipe_revision=_stored_integer(
                value.get("recipe_revision"),
                "RecipeApplication Recipe revision",
            ),
            recipe_semantic_hash=_stored_text(
                value.get("recipe_semantic_hash"),
                "RecipeApplication semantic hash",
            ),
            target_binding_id=_stored_text(
                value.get("target_binding_id"),
                "RecipeApplication TargetBinding",
            ),
            physical_binding_hash=_stored_text(
                value.get("physical_binding_hash"),
                "RecipeApplication physical binding hash",
            ),
            parameter_values_hash=_stored_text(
                value.get("parameter_values_hash"),
                "RecipeApplication parameter values hash",
            ),
            status=RecipeApplicationStatus(
                _stored_text(value.get("status"), "RecipeApplication status")
            ),
            issue_hash=_stored_text(
                value.get("issue_hash"),
                "RecipeApplication issue hash",
            ),
            mapping_id=_stored_optional_text(
                value.get("mapping_id"),
                "RecipeApplication Mapping",
            ),
            mapping_content_hash=_stored_optional_text(
                value.get("mapping_content_hash"),
                "RecipeApplication Mapping content hash",
            ),
            evidence_hash=_stored_text(
                value.get("evidence_hash"),
                "RecipeApplication evidence hash",
            ),
            created_at=_stored_datetime(
                value.get("created_at"),
                "RecipeApplication creation time",
            ),
            updated_at=_stored_datetime(
                value.get("updated_at"),
                "RecipeApplication update time",
            ),
        )

    @classmethod
    def _application_from_row(
        cls,
        value: Mapping[str, object],
    ) -> RunRecipeApplication:
        return cls._application_from_dict(value)

    @staticmethod
    def _production_binding_from_dict(
        value: Mapping[str, object],
    ) -> ProductionRunBinding:
        def optional(key: str) -> str | None:
            return _stored_optional_text(value.get(key), f"Production binding {key}")

        return ProductionRunBinding(
            production_run_binding_id=_stored_text(
                value.get("production_run_binding_id"),
                "Production binding identifier",
            ),
            project_id=_stored_text(
                value.get("project_id"),
                "Production binding Project",
            ),
            migration_run_id=_stored_text(
                value.get("migration_run_id"),
                "Production binding MigrationRun",
            ),
            data_version_id=_stored_text(
                value.get("data_version_id"),
                "Production binding DataVersion",
            ),
            setup_workspace_id=_stored_text(
                value.get("setup_workspace_id"),
                "Production binding setup workspace",
            ),
            cutover_selection_id=_stored_text(
                value.get("cutover_selection_id"),
                "Production binding cutover selection",
            ),
            qualification_id=_stored_text(
                value.get("qualification_id"),
                "Production binding qualification",
            ),
            cutover_plan_id=_stored_text(
                value.get("cutover_plan_id"),
                "Production binding cutover plan",
            ),
            cutover_plan_revision=_stored_integer(
                value.get("cutover_plan_revision"),
                "Production binding cutover plan revision",
            ),
            plan_content_hash=_stored_text(
                value.get("plan_content_hash"),
                "Production binding plan content hash",
            ),
            test_target_binding_hash=_stored_text(
                value.get("test_target_binding_hash"),
                "Production binding Test target hash",
            ),
            state=ProductionRunBindingState(
                _stored_text(value.get("state"), "Production binding state")
            ),
            target_binding_id=optional("target_binding_id"),
            read_credential_generation=optional("read_credential_generation"),
            write_credential_generation=optional("write_credential_generation"),
            write_principal_hash=optional("write_principal_hash"),
            write_permission_hash=optional("write_permission_hash"),
            write_context_hash=optional("write_context_hash"),
            parameter_values_hash=optional("parameter_values_hash"),
            control_values_hash=optional("control_values_hash"),
            activation_evidence_hash=optional("activation_evidence_hash"),
            created_at=_stored_datetime(
                value.get("created_at"),
                "Production binding creation time",
            ),
            activated_at=_stored_optional_datetime(
                value.get("activated_at"),
                "Production binding activation time",
            ),
            contract_version=_stored_integer(
                value.get("contract_version"),
                "Production binding contract version",
            ),
        )

    @staticmethod
    def _insert_issues(connection, application_id, issues) -> None:
        if not issues:
            return
        connection.executemany(
            "INSERT INTO recipe_application_issue VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                [
                    application_id,
                    ordinal,
                    issue.code,
                    issue.level.value,
                    issue.message,
                    issue.recovery_action,
                    canonical_json(list(issue.recipe_ids)),
                    content_hash(issue.to_dict()),
                ]
                for ordinal, issue in enumerate(issues, start=1)
            ],
        )

    @staticmethod
    def _issue_from_dict(value: Mapping[str, object]) -> MigrationRunPlanIssue:
        return MigrationRunPlanIssue(
            code=_stored_text(value.get("code"), "run issue code"),
            level=MigrationRunPlanIssueLevel(
                _stored_text(value.get("level"), "run issue level")
            ),
            message=_stored_text(value.get("message"), "run issue message"),
            recovery_action=_stored_text(
                value.get("recovery_action"),
                "run issue recovery action",
            ),
            recipe_ids=_stored_texts(
                value.get("recipe_ids"),
                "run issue Recipe identifiers",
            ),
        )

    @classmethod
    def _issue_from_row(cls, value: Mapping[str, object]) -> MigrationRunPlanIssue:
        issue = cls._issue_from_dict(
            {
                **dict(value),
                "recipe_ids": json.loads(str(value["recipe_ids_json"])),
            }
        )
        if content_hash(issue.to_dict()) != str(value["content_hash"]):
            raise MigrationConflictError("Stored RecipeApplication issue is invalid")
        return issue
