"""Expose read-only current-evidence projections to browser presenters.

``BrowserQueryService`` deliberately contains transparent forwarding methods:
it gives routes one typed read facade
without mixing queries into command services or exposing DuckDB directly.
These one-line forwarders are documented by their repository port and return
type and are an explicit docstring-coverage exception.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

from impodo.application.data_version.inspection import SourceFileCatalog
from impodo.application.workspace.mapping.field_effects import (
    FieldEffectsProjection,
    FieldEffectsRepository,
)
from impodo.domain.preparation.quality import (
    QualityCollisionGroup,
    QualityReviewPage,
    QualityRuleSet,
)
from impodo.domain.workspace.contracts import (
    MappingWorkingDraft,
    OdooModelCatalog,
    OdooSchemaCatalog,
    SourceConfiguration,
    SourceSelection,
)
from impodo.domain.workspace.derived_entities import DerivedEntityPlan
from impodo.domain.workspace.workbench import WorkspaceState

from ..domain.mapping.artifacts import MappingRevision, MappingSubmission
from ..domain.mapping.validation.evidence import MappingValidationResult
from ..domain.odoo_capture import OdooCaptureSelection
from ..domain.odoo_relationship_scope import OdooRelationshipScope
from ..domain.schema.governance import SchemaGovernance
from ..domain.source_snapshot import SourceSnapshot
from ..domain.staging.transformation_impact import (
    TransformationImpactFilter,
    TransformationImpactIdentity,
    TransformationImpactPage,
    TransformationImpactRow,
    TransformationImpactSnapshot,
)
from .data_version.source_packages import DataVersionSourcePackage
from .workspace.mapping.field_catalog import (
    MappingFieldCatalogQueryRepository,
    MappingFieldCatalogSnapshot,
)


@dataclass(frozen=True, slots=True)
class SourceReviewPage:
    """One verified set of workspace state and source choices for page rendering."""

    workspace_state: WorkspaceState
    catalogs: tuple[SourceFileCatalog, ...]
    configurations: tuple[SourceConfiguration, ...]
    selection: SourceSelection | None
    company_scope_selected: bool = False


class WorkspaceStateQueryRepository(Protocol):
    """Read current mutable workspace state."""

    def get(self, workspace_id: str) -> WorkspaceState: ...
    def get_with_source_package(
        self, workspace_id: str, *, verified_package: DataVersionSourcePackage | None = None,
    ) -> tuple[WorkspaceState, DataVersionSourcePackage]: ...
    def has_audit_event(self, workspace_id: str, event_type: str) -> bool: ...


class SourceQueryRepository(Protocol):
    """Read current Source data catalogs, confirmations, and selections."""

    def get_source_review(
        self, workspace_id: str, workspace_state: WorkspaceState,
        package: DataVersionSourcePackage,
    ) -> SourceReviewPage: ...

    def get_source_catalogs(
        self, workspace_id: str
    ) -> tuple[SourceFileCatalog, ...]: ...
    def get_source_configurations(
        self, workspace_id: str
    ) -> tuple[SourceConfiguration, ...]: ...
    def get_source_selection(self, workspace_id: str) -> SourceSelection | None: ...
    def get_current_source_snapshots(
        self, workspace_id: str
    ) -> tuple[SourceSnapshot, ...]: ...
    def get_current_odoo_capture_selection(
        self, workspace_id: str
    ) -> OdooCaptureSelection | None: ...
    def get_current_odoo_capture_selections(
        self, workspace_id: str
    ) -> tuple[OdooCaptureSelection, ...]: ...
    def get_current_odoo_relationship_scope(
        self, workspace_id: str
    ) -> OdooRelationshipScope | None: ...


class MappingSourceQueryRepository(Protocol):
    """Read the DataVersion datasets selected for one MigrationWorkspace."""

    def get_mapping_source_selection(
        self, workspace_id: str
    ) -> SourceSelection | None: ...

    def get_mapping_source_selection_with_package(
        self, workspace_id: str,
    ) -> tuple[SourceSelection, DataVersionSourcePackage] | None: ...


class DerivedEntityQueryRepository(Protocol):
    """Read the current source-preparation plan used by mapping presenters."""

    def get_derived_entity_plan(
        self, workspace_id: str
    ) -> DerivedEntityPlan | None: ...


class SchemaQueryRepository(Protocol):
    """Read current Odoo model, schema, and key-governance evidence."""

    def get_odoo_model_catalog(
        self, workspace_id: str
    ) -> OdooModelCatalog | None: ...
    def get_odoo_schema_catalog(
        self, workspace_id: str
    ) -> OdooSchemaCatalog | None: ...
    def get_schema_governance(
        self, workspace_id: str
    ) -> SchemaGovernance | None: ...


class MappingQueryRepository(Protocol):
    """Read current or selected Match data evidence."""

    def get_mapping_working_draft(
        self, workspace_id: str
    ) -> MappingWorkingDraft | None: ...
    def get_mapping_revision(
        self, workspace_id: str, version: int | None = None
    ) -> MappingRevision | None: ...
    def get_mapping_validation(
        self, workspace_id: str, version: int
    ) -> MappingValidationResult | None: ...
    def get_mapping_submission(
        self, workspace_id: str, version: int | None = None
    ) -> MappingSubmission | None: ...


class QualityQueryRepository(Protocol):
    """Read current quality configuration and bounded review projections."""

    def get_current_quality_ruleset(
        self, workspace_id: str
    ) -> QualityRuleSet | None: ...
    def get_quality_review_page(
        self,
        workspace_id: str,
        run_id: str,
        *,
        status: str,
        dataset: str,
        page: int,
        page_size: int,
        include_run_cause_counts: bool = False,
    ) -> QualityReviewPage: ...
    def get_quality_cause_review_page(
        self,
        workspace_id: str,
        run_id: str,
        cause_key: str,
        *,
        page: int,
        page_size: int,
        direct_only: bool = False,
    ) -> QualityReviewPage: ...
    def get_quality_collision_groups(
        self, workspace_id: str, run_id: str, row_ids: tuple[str, ...]
    ) -> dict[str, QualityCollisionGroup]: ...
    def get_quality_collision_group_sizes(
        self, workspace_id: str, run_id: str, row_ids: tuple[str, ...],
    ) -> dict[str, int]: ...


class TransformationImpactQueryRepository(FieldEffectsRepository, Protocol):
    """Read bounded transformation-impact snapshots, pages, and export rows."""

    def get_transformation_impact_snapshot(
        self,
        workspace_id: str,
        identity: TransformationImpactIdentity,
    ) -> TransformationImpactSnapshot | None: ...
    def get_transformation_impact_page(
        self,
        workspace_id: str,
        identity: TransformationImpactIdentity,
        filters: TransformationImpactFilter,
        *,
        page_size: int,
        after: int | None = None,
        before: int | None = None,
    ) -> TransformationImpactPage: ...
    def iter_transformation_impact_rows(
        self,
        workspace_id: str,
        identity: TransformationImpactIdentity,
        filters: TransformationImpactFilter,
    ) -> Iterator[TransformationImpactRow]: ...


class BrowserQueryService:
    """Expose browser reads through explicit workflow repositories.

    Methods intentionally perform no validation, mutation, or evidence
    selection beyond forwarding their explicit parameters. Command services
    remain the only route for lifecycle changes.
    """

    def __init__(
        self,
        workspace_states: WorkspaceStateQueryRepository,
        sources: SourceQueryRepository,
        derived_entities: DerivedEntityQueryRepository,
        schemas: SchemaQueryRepository,
        mappings: MappingQueryRepository,
        mapping_field_catalogs: MappingFieldCatalogQueryRepository,
        quality: QualityQueryRepository,
        transformation_impacts: TransformationImpactQueryRepository,
        mapping_sources: MappingSourceQueryRepository,
    ) -> None:
        self._workspace_states = workspace_states
        self._sources = sources
        self._derived_entities = derived_entities
        self._schemas = schemas
        self._mappings = mappings
        self._mapping_field_catalogs = mapping_field_catalogs
        self._quality = quality
        self._transformation_impacts = transformation_impacts
        self._mapping_sources = mapping_sources

    def get(self, workspace_id: str) -> WorkspaceState:
        return self._workspace_states.get(workspace_id)

    def get_with_verified_source(
        self, workspace_id: str, package: DataVersionSourcePackage,
    ) -> WorkspaceState:
        """Read live workspace settings against the source already verified for this command."""
        state, _ = self._workspace_states.get_with_source_package(
            workspace_id, verified_package=package,
        )
        return state

    def get_source_page(self, workspace_id: str) -> SourceReviewPage:
        """Build source review from the package already verified for workspace state."""

        workspace_state, package = self._workspace_states.get_with_source_package(
            workspace_id
        )
        return self._sources.get_source_review(workspace_id, workspace_state, package)

    def has_workspace_audit_event(self, workspace_id: str, event_type: str) -> bool:
        return self._workspace_states.has_audit_event(workspace_id, event_type)

    def get_source_catalogs(
        self, workspace_id: str
    ) -> tuple[SourceFileCatalog, ...]:
        return self._sources.get_source_catalogs(workspace_id)

    def get_source_configurations(
        self, workspace_id: str
    ) -> tuple[SourceConfiguration, ...]:
        return self._sources.get_source_configurations(workspace_id)

    def get_source_selection(self, workspace_id: str) -> SourceSelection | None:
        return self._sources.get_source_selection(workspace_id)

    def get_mapping_source_selection(
        self, workspace_id: str
    ) -> SourceSelection | None:
        return self._mapping_sources.get_mapping_source_selection(workspace_id)

    def get_mapping_source_selection_with_package(
        self, workspace_id: str,
    ) -> tuple[SourceSelection, DataVersionSourcePackage] | None:
        return self._mapping_sources.get_mapping_source_selection_with_package(workspace_id)

    def get_current_source_snapshots(
        self, workspace_id: str
    ) -> tuple[SourceSnapshot, ...]:
        return self._sources.get_current_source_snapshots(workspace_id)

    def get_current_odoo_capture_selection(
        self, workspace_id: str
    ) -> OdooCaptureSelection | None:
        return self._sources.get_current_odoo_capture_selection(workspace_id)

    def get_current_odoo_capture_selections(
        self, workspace_id: str
    ) -> tuple[OdooCaptureSelection, ...]:
        return self._sources.get_current_odoo_capture_selections(workspace_id)

    def get_current_odoo_relationship_scope(
        self,
        workspace_id: str,
    ) -> OdooRelationshipScope | None:
        return self._sources.get_current_odoo_relationship_scope(workspace_id)

    def get_derived_entity_plan(
        self, workspace_id: str
    ) -> DerivedEntityPlan | None:
        return self._derived_entities.get_derived_entity_plan(workspace_id)

    def get_odoo_model_catalog(
        self, workspace_id: str
    ) -> OdooModelCatalog | None:
        return self._schemas.get_odoo_model_catalog(workspace_id)

    def get_odoo_schema_catalog(
        self, workspace_id: str
    ) -> OdooSchemaCatalog | None:
        return self._schemas.get_odoo_schema_catalog(workspace_id)

    def get_schema_governance(
        self, workspace_id: str
    ) -> SchemaGovernance | None:
        return self._schemas.get_schema_governance(workspace_id)

    def get_mapping_working_draft(
        self, workspace_id: str
    ) -> MappingWorkingDraft | None:
        return self._mappings.get_mapping_working_draft(workspace_id)

    def get_mapping_revision(
        self, workspace_id: str, version: int | None = None
    ) -> MappingRevision | None:
        return self._mappings.get_mapping_revision(workspace_id, version)

    def get_mapping_field_catalog_snapshot(
        self,
        workspace_id: str,
    ) -> MappingFieldCatalogSnapshot:
        return self._mapping_field_catalogs.get_mapping_field_catalog_snapshot(
            workspace_id
        )

    def get_mapping_validation(
        self, workspace_id: str, version: int
    ) -> MappingValidationResult | None:
        return self._mappings.get_mapping_validation(workspace_id, version)

    def get_mapping_submission(
        self, workspace_id: str, version: int | None = None
    ) -> MappingSubmission | None:
        return self._mappings.get_mapping_submission(workspace_id, version)

    def get_current_quality_ruleset(
        self, workspace_id: str
    ) -> QualityRuleSet | None:
        return self._quality.get_current_quality_ruleset(workspace_id)

    def get_quality_review_page(
        self,
        workspace_id: str,
        run_id: str,
        *,
        status: str,
        dataset: str,
        page: int,
        page_size: int,
        include_run_cause_counts: bool = False,
    ) -> QualityReviewPage:
        return self._quality.get_quality_review_page(
            workspace_id,
            run_id,
            status=status,
            dataset=dataset,
            page=page,
            page_size=page_size,
            include_run_cause_counts=include_run_cause_counts,
        )

    def get_quality_cause_review_page(
        self,
        workspace_id: str,
        run_id: str,
        cause_key: str,
        *,
        page: int,
        page_size: int,
        direct_only: bool = False,
    ) -> QualityReviewPage:
        return self._quality.get_quality_cause_review_page(
            workspace_id,
            run_id,
            cause_key,
            page=page,
            page_size=page_size,
            direct_only=direct_only,
        )

    def get_quality_collision_group_sizes(
        self, workspace_id: str, run_id: str, row_ids: tuple[str, ...],
    ) -> dict[str, int]:
        return self._quality.get_quality_collision_group_sizes(workspace_id, run_id, row_ids)

    def get_quality_collision_groups(
        self, workspace_id: str, run_id: str, row_ids: tuple[str, ...]
    ) -> dict[str, QualityCollisionGroup]:
        return self._quality.get_quality_collision_groups(
            workspace_id, run_id, row_ids
        )

    def get_transformation_impact_snapshot(
        self,
        workspace_id: str,
        identity: TransformationImpactIdentity,
    ) -> TransformationImpactSnapshot | None:
        return self._transformation_impacts.get_transformation_impact_snapshot(
            workspace_id, identity
        )

    def get_transformation_field_effects(
        self, workspace_id: str, identity: TransformationImpactIdentity | None,
        fields: tuple[tuple[str, str], ...],
    ) -> FieldEffectsProjection:
        """Forward one value-free field page to its deployment-owned repository."""
        return self._transformation_impacts.get_transformation_field_effects(workspace_id, identity, fields)

    def get_transformation_impact_page(
        self,
        workspace_id: str,
        identity: TransformationImpactIdentity,
        filters: TransformationImpactFilter,
        *,
        page_size: int,
        after: int | None = None,
        before: int | None = None,
    ) -> TransformationImpactPage:
        return self._transformation_impacts.get_transformation_impact_page(
            workspace_id,
            identity,
            filters,
            page_size=page_size,
            after=after,
            before=before,
        )

    def iter_transformation_impact_rows(
        self,
        workspace_id: str,
        identity: TransformationImpactIdentity,
        filters: TransformationImpactFilter,
    ) -> Iterator[TransformationImpactRow]:
        return self._transformation_impacts.iter_transformation_impact_rows(
            workspace_id, identity, filters
        )
