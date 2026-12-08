"""Compare retained Odoo captures locally using reviewed source generations.

Protected source identifiers are valid only inside one reviewed database
and read scope. A report carries aggregate counts, never raw origins or
business values, and is not destination matching or write authority.
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from typing import Protocol

from impodo.application.data_version.source_snapshots import (
    validate_snapshot_for_dataset,
)
from impodo.application.odoo_saved_archive_use import hold_saved_read
from impodo.application.odoo_saved_data_service import SavedOdooDataService
from impodo.application.shared.artifacts import ArtifactStoreError
from impodo.application.shared.secrets import SecretStoreError
from impodo.application.workspace.access import (
    WorkspaceAccessContext,
    bind_workspace_access_context,
)
from impodo.domain.odoo_capture import OdooCaptureFilterClause, OdooCaptureSelection
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.odoo_provenance import OdooCaptureManifest, OdooOriginBatch
from impodo.domain.odoo_relationship_scope import OdooRelationshipScope
from impodo.domain.odoo_saved_data import SavedOdooDataDefinition, SavedOdooDataVersion
from impodo.domain.odoo_saved_data_retention import (
    SavedOdooVersionRetiredError,
    SavedOdooVersionUse,
    SavedOdooVersionUseKind,
)
from impodo.domain.odoo_source_capture import validate_odoo_capture_selection_reference
from impodo.domain.project.foundation import require_revision
from impodo.domain.shared.access import Actor, AuthorizationError, Capability
from impodo.domain.source_snapshot import SourceSnapshot
from impodo.domain.workspace.contracts import OdooSchemaCatalog
from impodo.domain.workspace.errors import WorkspaceError


@dataclass(frozen=True, slots=True)
class SavedOdooModelChanges:
    """Aggregate one complete comparable model; no source IDs leave the reader."""

    model: str
    added: int
    changed: int
    removed: int
    unchanged: int


@dataclass(frozen=True, slots=True)
class SavedOdooVersionComparison:
    """An explicit unavailable reason or complete per-model comparison results."""

    previous: int
    current: int
    models: tuple[SavedOdooModelChanges, ...] = ()
    unavailable: str | None = None


class SavedOdooSnapshotComparison(Protocol):
    """Read two exact typed snapshots with their independently verified origins."""

    def compare(
        self,
        model: str,
        previous: SourceSnapshot,
        current: SourceSnapshot,
        previous_origins: tuple[OdooOriginBatch, ...],
        current_origins: tuple[OdooOriginBatch, ...],
    ) -> SavedOdooModelChanges: ...


class SavedOdooComparisonUnavailable(ValueError):
    """A bounded comparison lacks sufficient stable identity or artifact evidence."""


@dataclass(frozen=True, slots=True)
class _VersionEvidence:
    version: SavedOdooDataVersion
    owner: WorkspaceAccessContext
    binding: OdooDatabaseBinding
    schema: OdooSchemaCatalog
    plans: dict[str, OdooCaptureSelection]
    snapshots: dict[str, SourceSnapshot]
    manifests: dict[str, OdooCaptureManifest]
    relationship_scope: OdooRelationshipScope | None
    filters: dict[str, tuple[OdooCaptureFilterClause, ...]]


class SavedOdooVersionComparisonService:
    """Authorize and compare adjacent immutable versions without contacting Odoo."""

    def __init__(
        self, saved_data: SavedOdooDataService, reader: SavedOdooSnapshotComparison
    ) -> None:
        self.saved_data = saved_data
        self.reader = reader

    def compare_previous(
        self,
        project_id: str,
        saved_data_id: str,
        version_number: int,
        *,
        actor: Actor,
    ) -> SavedOdooVersionComparison:
        """Compare against the immediately preceding capture in the same saved set."""

        require_revision(version_number, "version_number")
        self.saved_data.get(project_id, saved_data_id, actor=actor)
        repository = self.saved_data.repository
        current = repository.get_version(project_id, saved_data_id, version_number)
        if version_number == 1:
            return SavedOdooVersionComparison(
                0, 1, unavailable="There is no previous saved version."
            )
        try:
            previous = repository.get_version(project_id, saved_data_id, version_number - 1)
        except SavedOdooVersionRetiredError:
            return SavedOdooVersionComparison(
                version_number - 1, version_number,
                unavailable="The immediately preceding saved version has been retired.",
            )
        owners = tuple(
            self.saved_data.require_saved_version_owner(version, actor=actor)
            for version in (previous, current)
        )
        if previous.configuration_revision != current.configuration_revision:
            return SavedOdooVersionComparison(
                previous.version_number,
                current.version_number,
                unavailable="The capture configuration changed between these versions.",
            )
        configuration = repository.get_configuration(
            project_id,
            saved_data_id,
            current.configuration_revision,
        )
        claims: tuple[SavedOdooVersionUse, ...] = ()
        stack = ExitStack()
        try:
            holder = stack.enter_context(hold_saved_read(self.saved_data.read_holder_authority))
            claims = repository.acquire_version_uses(
                (previous, current), kind=SavedOdooVersionUseKind.COMPARISON, actor=actor.identity,
                read_holder=holder,
            )
            reviewed = self._binding(configuration.source_workspace_id, actor)
            expected = repository.get_configuration_source_binding(
                project_id,
                saved_data_id,
                current.configuration_revision,
            )
            if reviewed.content_hash != expected:
                raise SavedOdooComparisonUnavailable(
                    "The source database generation review is unavailable."
                )
            with bind_workspace_access_context(owners[0]):
                older = self._evidence(previous, owners[0], configuration, actor)
            with bind_workspace_access_context(owners[1]):
                newer = self._evidence(current, owners[1], configuration, actor)
            self._require_comparable(reviewed, older, newer)
            models = tuple(
                self._compare_model(older, newer, model, actor)
                for model in sorted(older.manifests)
            )
        except SavedOdooComparisonUnavailable as error:
            return SavedOdooVersionComparison(
                previous.version_number, current.version_number, unavailable=str(error)
            )
        except AuthorizationError:
            raise
        except (
            ArtifactStoreError,
            SecretStoreError,
            WorkspaceError,
            ValueError,
            OSError,
        ):
            # Never echo backend/path/parser diagnostics or partial counts from
            # a failed protected read. Both original versions remain unchanged.
            return SavedOdooVersionComparison(
                previous.version_number,
                current.version_number,
                unavailable="The complete saved evidence could not be verified. Check the retained versions and their protected data.",
            )
        finally:
            try:
                if claims:
                    repository.release_version_uses(claims, actor=actor.identity)
            finally:
                stack.close()
        return SavedOdooVersionComparison(
            previous.version_number, current.version_number, models
        )

    def _binding(self, workspace_id: str, actor: Actor) -> OdooDatabaseBinding:
        owner = self.saved_data.access.require(
            actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=workspace_id
        )
        with bind_workspace_access_context(owner):
            state = self.saved_data.states.repository.get(workspace_id)
            # Historical evidence can be compared after a later declared reset;
            # this is not authority to read or write the live historical source.
            binding = self.saved_data.database_bindings.get(
                workspace_id,
                OdooDatabaseBindingRole.SOURCE,
                base_url=state.odoo_base_url,
                database=state.odoo_database,
                actor=actor,
                capability=Capability.PROTECTED_EVIDENCE_READ,
            )
        if binding is None:
            raise SavedOdooComparisonUnavailable(
                "The source database generation review is unavailable."
            )
        return binding

    def _evidence(
        self,
        version: SavedOdooDataVersion,
        owner: WorkspaceAccessContext,
        configuration: SavedOdooDataDefinition,
        actor: Actor,
    ) -> _VersionEvidence:
        workspace_id = version.workspace_id
        evidence = self.saved_data.evidence
        state = self.saved_data.states.repository.get(workspace_id)
        schema = evidence.get_odoo_schema_catalog(workspace_id)
        source = evidence.get_source_selection(workspace_id)
        manifests = self.saved_data.provenance.current_manifests(
            workspace_id, actor=actor
        )
        plans = {
            item.model: item
            for item in evidence.get_current_odoo_capture_selections(workspace_id)
        }
        snapshots = {
            item.dataset_id: item
            for item in evidence.get_current_source_snapshots(workspace_id)
        }
        if (
            schema is None
            or source is None
            or source.data_version_id != version.data_version_id
            or source.content_hash != version.source_selection_hash
            or tuple(sorted((item.model, item.content_hash) for item in manifests))
            != version.manifest_hashes
            or tuple(sorted((item.model, item.row_count) for item in manifests))
            != version.row_counts
            or state.odoo_company is None
            or state.odoo_company.binding_hash != configuration.source_company_hash
            or schema.connection_target_hash != configuration.source_target_hash
            or set(plans) != {item.model for item in manifests}
            or set(snapshots) != {item.dataset_id for item in manifests}
        ):
            raise SavedOdooComparisonUnavailable(
                "The retained capture evidence is incomplete or has changed."
            )
        datasets = {item.dataset_id: item for item in source.datasets}
        if set(datasets) != set(snapshots):
            raise SavedOdooComparisonUnavailable(
                "The retained capture coverage is incomplete."
            )
        by_model: dict[str, SourceSnapshot] = {}
        filters: dict[str, tuple[OdooCaptureFilterClause, ...]] = {}
        for manifest in manifests:
            plan = plans[manifest.model]
            snapshot = snapshots[manifest.dataset_id]
            if plan.discovery_omission_count:
                raise SavedOdooComparisonUnavailable(
                    "These versions contain approved relationship discovery omissions. Complete relationship coverage is required for comparison."
                )
            clauses = plan.filter_clauses
            if plan.protected_filter_artifact_hash is not None:
                reader = self.saved_data.sources.capture_filters
                if reader is None:
                    raise SavedOdooComparisonUnavailable(
                        "The protected source filter is unavailable."
                    )
                clauses = reader.read(version.project_id, plan)
            filters[manifest.model] = clauses
            validate_odoo_capture_selection_reference(plan, schema)
            validate_snapshot_for_dataset(
                source, datasets[manifest.dataset_id], snapshot
            )
            if (
                not manifest.binds_selection(plan)
                or manifest.data_version_id != version.data_version_id
                or snapshot.data_logical_hash != manifest.data_logical_hash
                or snapshot.parquet_sha256 != manifest.data_sha256
                or snapshot.parquet_storage_key != manifest.data_storage_key
                or snapshot.row_count != manifest.row_count
            ):
                raise SavedOdooComparisonUnavailable(
                    "The retained capture evidence has different bindings."
                )
            by_model[manifest.model] = snapshot
        return _VersionEvidence(
            version,
            owner,
            self._binding(workspace_id, actor),
            schema,
            plans,
            by_model,
            {item.model: item for item in manifests},
            self.saved_data.states.repository.get_current_odoo_relationship_scope(
                workspace_id
            ),
            filters,
        )

    @staticmethod
    def _require_comparable(
        reviewed: OdooDatabaseBinding, older: _VersionEvidence, newer: _VersionEvidence
    ) -> None:
        if any(
            (
                item.binding.project_id,
                item.binding.organization_id,
                item.binding.scope_hash,
                item.binding.generation_hash,
            )
            != (
                reviewed.project_id,
                reviewed.organization_id,
                reviewed.scope_hash,
                reviewed.generation_hash,
            )
            for item in (older, newer)
        ):
            raise SavedOdooComparisonUnavailable(
                "The source database generation changed between these versions."
            )
        if (
            _read_scope(older.schema) != _read_scope(newer.schema)
            or _relationship_scope(older.relationship_scope)
            != _relationship_scope(newer.relationship_scope)
            or set(older.manifests) != set(newer.manifests)
            or older.filters != newer.filters
            or any(
                _plan_scope(older.plans[model]) != _plan_scope(newer.plans[model])
                or older.snapshots[model].schema != newer.snapshots[model].schema
                for model in older.manifests
            )
        ):
            raise SavedOdooComparisonUnavailable(
                "The captured models, fields, access or relationship scope changed between these versions."
            )

    def _compare_model(
        self, older: _VersionEvidence, newer: _VersionEvidence, model: str, actor: Actor
    ) -> SavedOdooModelChanges:
        origins = []
        for item in (older, newer):
            manifest = item.manifests[model]
            with bind_workspace_access_context(item.owner):
                result = self.saved_data.provenance.read_current_origins(
                    item.version.workspace_id,
                    actor=actor,
                    dataset_id=manifest.dataset_id,
                )
            if result is None:
                raise SavedOdooComparisonUnavailable(
                    "The protected source identities are unavailable."
                )
            origins.append(result[1])
        return self.reader.compare(
            model,
            older.snapshots[model],
            newer.snapshots[model],
            origins[0],
            origins[1],
        )


def _read_scope(schema: OdooSchemaCatalog) -> tuple[object, ...]:
    return (
        schema.odoo_version,
        schema.policy_hash,
        schema.connection_target_hash,
        schema.read_principal_hash,
        schema.read_permission_hash,
        schema.read_context_hash,
        schema.models,
    )


def _relationship_scope(scope: OdooRelationshipScope | None) -> object:
    if scope is None:
        return None
    return (scope.root_models, scope.decisions, scope.explicit_actions_by_model)


def _plan_scope(plan: OdooCaptureSelection) -> tuple[object, ...]:
    # Ciphertext hashes change on re-encryption, not on meaning. Exact filter
    # clauses are compared separately after protected reads.
    return (
        plan.field_names,
        plan.filter_policy,
        plan.filter_clauses,
        plan.capture_role,
        plan.consistency,
        plan.policy_hash,
        plan.protected_filter_artifact_hash is not None,
        plan.discovery_omission_count,
        plan.protected_discovery_omission_hash is not None,
    )
