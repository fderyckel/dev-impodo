"""Confirm source structure and freeze mapping-ready datasets.

Layer: application service.

After isolated inspection, ``SourceWorkspaceService.confirm_source`` binds
chosen tables and warning acknowledgement to an exact catalog.
``freeze_selection`` then creates stable dataset/column identities consumed by
schema, derived-entity, mapping, staging, and preflight workflows. It captures
and rechecks local metadata around immutable snapshot publication, releasing
database owners before source-byte work. It performs no Odoo access.

See ``docs/architecture/python-code-map.md``,
``docs/developer/contracts/evidence-lifecycle.md``, and
``tests/integration/duckdb/test_workspace.py``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from threading import RLock
from typing import Protocol
from uuid import uuid4

from impodo.application.data_version.inspection import (
    SourceFileCatalog,
    SourceInspectionError,
    SourceTableCatalog,
)
from impodo.application.data_version.source_snapshots import (
    SourceSnapshotPublisher,
)
from impodo.application.shared.artifacts import (
    ArtifactStoreError,
    DataVersionSourceArtifactStore,
)
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.application.workspace.access import (
    WorkspaceAccessContext,
    WorkspaceAccessService,
)
from impodo.domain.odoo.compatibility import OdooOperation, assess_odoo_operation
from impodo.domain.preparation.source import SourceLoadError
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.contracts import (
    WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION,
    OdooSchemaCatalog,
    SchemaField,
    SchemaOrigin,
    SourceConfiguration,
    SourceDataset,
    SourceDatasetColumn,
    SourceSelection,
)
from impodo.domain.workspace.errors import (
    OdooCapturePolicyRefreshRequired,
    WorkspaceError,
)
from impodo.domain.workspace.workbench import (
    SourceMode,
    WorkspaceState,
    WorkspaceStatus,
)

from ..domain.guided_odoo_capture import (
    GuidedOdooCaptureMode,
    GuidedOdooCapturePlanDraft,
)
from ..domain.odoo_capture import (
    DISCOVERY_OMISSION_CONTRACT_VERSION,
    MAX_ODOO_CAPTURE_ROWS,
    ODOO_CAPTURE_PAGE_SIZES,
    OdooCaptureContractError,
    OdooCaptureFilterClause,
    OdooCaptureFilterOperator,
    OdooCaptureFilterPolicy,
    OdooCaptureRole,
    OdooCaptureSelection,
    OdooDiscoveryLink,
    require_consistent_odoo_capture_selection_set,
)
from ..domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
)
from ..domain.odoo_source_capture import (
    OdooSourceCaptureConfigurationError,
    is_odoo_capture_filter_field,
    is_odoo_capture_value_field,
    plan_odoo_source_capture,
)
from ..domain.odoo_source_policy import (
    OdooSourcePolicy,
    odoo_source_policy_from_hash,
    odoo_source_policy_hash,
)
from ..domain.serialization import content_hash
from ..domain.source_binding import FileSourceBinding, require_file_source
from ..domain.source_snapshot import (
    SourceSnapshot,
)
from .odoo_capture_filters import OdooCaptureFilterStore


def odoo_capture_schema_policy_is_current(schema: OdooSchemaCatalog) -> bool:
    """Resolve the current capture policy from the verified Odoo major."""
    decision = assess_odoo_operation(schema.odoo_version, OdooOperation.CAPTURE_SOURCE)
    major = decision.version.major
    return bool(
        decision.allowed and major is not None
        and schema.policy_hash == odoo_source_policy_hash(major)
    )


def _typed_capture_filter_value(value: str, field_type: str) -> bool | int | str:
    """Convert browser values without coercing literal text or numeric blanks."""
    if field_type == "boolean":
        if value not in {"true", "false"}:
            raise WorkspaceError("Use true or false for a Boolean source filter")
        return value == "true"
    if field_type == "integer":
        if len(value) > 20 or not re.fullmatch(r"-?(0|[1-9][0-9]*)", value):
            raise WorkspaceError("Use a whole number for this source filter")
        number = int(value)
        if not -(2**63) <= number < 2**63:
            raise WorkspaceError("Source filter number is outside the supported range")
        return number
    return value


def _capture_filter_clause(
    *,
    field: SchemaField,
    operator: OdooCaptureFilterOperator,
    value: str,
    policy: OdooSourcePolicy,
) -> OdooCaptureFilterClause:
    """Parse a bounded exact value or a newline-separated set for one field."""
    raw_values = (
        value.replace("\r\n", "\n").replace("\r", "\n").removesuffix("\n").split("\n")
        if operator is OdooCaptureFilterOperator.IN_SET else [value]
    )
    if not raw_values or any(not item for item in raw_values):
        raise WorkspaceError("Enter a nonempty value on each filter line")
    if operator is OdooCaptureFilterOperator.IN_SET and len(raw_values) > policy.max_filter_set_members:
        raise WorkspaceError(f"Enter at most {policy.max_filter_set_members} source filter values")
    try:
        return OdooCaptureFilterClause(
            field_name=field.name,
            operator=operator,
            values=tuple(_typed_capture_filter_value(item, field.type) for item in raw_values),
        )
    except OdooCaptureContractError as error:
        raise WorkspaceError(str(error)) from error


def _capture_filter_clauses(
    rows: tuple[tuple[str, str, str], ...],
    fields_by_name: Mapping[str, SchemaField],
    policy_hash: str,
) -> tuple[OdooCaptureFilterClause, ...]:
    """Validate distinct bounded predicates before reading or writing filter artifacts."""
    policy = odoo_source_policy_from_hash(policy_hash)
    if policy is None:
        raise WorkspaceError("Refresh the source capture policy before adding filters")
    if len(rows) > policy.max_filter_clauses:
        raise WorkspaceError(f"Choose at most {policy.max_filter_clauses} source filters")
    clauses: dict[str, OdooCaptureFilterClause] = {}
    value_bytes = 0
    for field_name, raw_operator, value in rows:
        if not all(isinstance(item, str) for item in (field_name, raw_operator, value)):
            raise WorkspaceError("Odoo source filter input is invalid")
        try:
            operator = OdooCaptureFilterOperator(raw_operator or "EQUALS")
        except ValueError as error:
            raise WorkspaceError("Choose a supported source filter operator") from error
        if not field_name and not value and operator is OdooCaptureFilterOperator.EQUALS:
            continue
        field = fields_by_name.get(field_name)
        if (
            field is None
            or not is_odoo_capture_filter_field(field)
            or field_name in {"id", "write_date", "active"}
            or not value
        ):
            raise WorkspaceError("Choose an eligible source filter field and value")
        if field_name in clauses:
            raise WorkspaceError("Choose a different field for each source filter")
        if len(value) > policy.max_filter_bytes:
            raise WorkspaceError("Source filter values exceed the supported size")
        value_bytes += len(value.encode("utf-8"))
        if value_bytes > policy.max_filter_bytes:
            raise WorkspaceError("Source filter values exceed the supported size")
        clauses[field_name] = _capture_filter_clause(
            field=field, operator=operator, value=value, policy=policy,
        )
    if clauses and not rows[0][0]:
        raise WorkspaceError("Choose the first source filter before adding another one")
    return tuple(clauses[name] for name in sorted(clauses))


def _dataset_name_violations(name: str) -> tuple[str, ...]:
    """Explain each stable dataset-name rule that ``name`` breaks."""

    if not name:
        return ("Enter a name.",)
    violations: list[str] = []
    if len(name) > 63:
        violations.append("Use no more than 63 characters.")
    if not re.match(r"^[a-z]", name):
        violations.append("Start with a lowercase letter from a to z.")
    if re.search(r"[^a-z0-9_]", name):
        violations.append(
            "Use only lowercase letters, numbers, and underscores."
        )
    return tuple(violations)


class WorkspaceStateReader(Protocol):
    """Read the workspace lifecycle needed before dataset freezing."""

    def get(self, workspace_id: str) -> WorkspaceState:
        """Return the project whose registration gates dataset freezing."""
        ...

    def get_current_odoo_relationship_scope(
        self,
        workspace_id: str,
    ) -> OdooRelationshipScope | None:
        """Return the reviewed relationship scope that owns capture roles."""
        ...


class SourceWorkspaceRepository(Protocol):
    """Persist catalogs, confirmations, and the current frozen selection."""

    def get_source_catalogs(
        self,
        workspace_id: str,
    ) -> tuple[SourceFileCatalog, ...]:
        """Return the current hash-bound catalog for each registered file."""
        ...

    def get_source_configurations(
        self,
        workspace_id: str,
    ) -> tuple[SourceConfiguration, ...]:
        """Return confirmed table/parsing choices in registered-file order."""
        ...

    def save_source_configuration(
        self,
        workspace_id: str,
        configuration: SourceConfiguration,
        *,
        actor: Actor,
    ) -> None:
        """Persist one exact catalog confirmation and retire its dependents."""
        ...

    def get_source_selection(self, workspace_id: str) -> SourceSelection | None:
        """Return the current complete frozen selection, if one exists."""
        ...

    def save_source_selection(
        self,
        workspace_id: str,
        selection: SourceSelection,
        *,
        actor: Actor,
    ) -> None:
        """Publish one selection version and invalidate derived/mapping evidence."""
        ...

    def publish_source_selection_with_snapshots(
        self,
        workspace_id: str,
        selection: SourceSelection,
        snapshots: Iterable[SourceSnapshot],
        *,
        actor: Actor,
    ) -> None:
        """Atomically publish one selection and all of its snapshot pointers."""
        ...

    def find_source_snapshot(
        self,
        workspace_id: str,
        dataset_id: str,
        logical_hash: str,
    ) -> SourceSnapshot | None:
        """Return a registered matching logical snapshot, when available."""
        ...

    def source_snapshot_storage_keys(self, workspace_id: str) -> frozenset[str]:
        """Return every immutable snapshot path referenced by DuckDB."""
        ...

    def get_current_odoo_capture_selection(
        self,
        workspace_id: str,
    ) -> OdooCaptureSelection | None:
        """Return the current protected Odoo capture selection."""

        ...

    def get_current_odoo_capture_selections(
        self,
        workspace_id: str,
    ) -> tuple[OdooCaptureSelection, ...]:
        """Return every current protected Odoo capture selection by model."""

        ...

    def save_odoo_capture_selection(
        self,
        workspace_id: str,
        selection: OdooCaptureSelection,
        *,
        actor: Actor,
    ) -> None:
        """Append and select one immutable bounded Odoo capture plan."""

        ...


class OdooCaptureSchemaReader(Protocol):
    """Read the exact schema evidence that an Odoo capture plan must bind."""

    def get_odoo_schema_catalog(
        self,
        workspace_id: str,
    ) -> OdooSchemaCatalog | None: ...


@dataclass(frozen=True, slots=True)
class _FileSelectionInput:
    """Bind one snapshot publication to its authorized source metadata."""

    access: WorkspaceAccessContext
    workspace: WorkspaceState
    catalogs: tuple[SourceFileCatalog, ...]
    configurations: tuple[SourceConfiguration, ...]
    previous: SourceSelection | None


class SourceWorkspaceService:
    """Own Source data confirmation and versioned dataset-freeze rules.

    Confirmation is per registered file and bound to its exact inspection
    catalog. Freezing requires every file to be confirmed, assigns stable
    logical keys, and publishes one complete ``SourceSelection`` version.
    """

    def __init__(
        self,
        workspace_states: WorkspaceStateReader,
        sources: SourceWorkspaceRepository,
        authorization: WorkspaceAccessService,
        artifacts: DataVersionSourceArtifactStore | None = None,
        *,
        schemas: OdooCaptureSchemaReader | None = None,
        capture_filters: OdooCaptureFilterStore | None = None,
        local_operation: LocalOperation | None = None,
    ) -> None:
        self.workspace_states = workspace_states
        self.sources = sources
        self.authorization = authorization
        self.artifacts = artifacts
        self.schemas = schemas
        self.capture_filters = capture_filters
        self._run_local = local_operation or direct_local_operation
        self.snapshot_publisher = (
            SourceSnapshotPublisher(artifacts) if artifacts is not None else None
        )
        self._snapshot_lock = RLock()

    def build_guided_odoo_capture_selections(
        self,
        workspace_id: str,
        *,
        drafts: Iterable[GuidedOdooCapturePlanDraft],
        schema: OdooSchemaCatalog,
        relationship_scope: OdooRelationshipScope,
        actor: Actor,
        page_size: int = 100,
        current_selections: Iterable[OdooCaptureSelection] = (),
        allow_partial: bool = False,
    ) -> tuple[OdooCaptureSelection, ...]:
        """Build a complete guided capture set without publishing any evidence.

        The caller supplies the final live schema and relationship scope that
        will be published atomically with the returned selections.  This method
        validates that every draft has the role and capture mode implied by
        that scope, binds all plans to the supplied schema identity, and makes
        no repository or protected-artifact writes.
        """

        context = self.authorization.require(
            actor,
            Capability.SOURCE_SELECT,
            workspace_id=workspace_id,
        )
        workspace_state = self.workspace_states.get(workspace_id)
        if workspace_state.status is not WorkspaceStatus.REGISTERED:
            raise WorkspaceError(
                "Register the project before selecting Odoo source records"
            )
        if workspace_state.source_mode is not SourceMode.ODOO:
            raise WorkspaceError(
                "Odoo capture selections are available only for Odoo-source projects"
            )
        if schema.workspace_id != workspace_id:
            raise WorkspaceError("The capture schema belongs to another workspace")
        if schema.origin is not SchemaOrigin.LIVE_API:
            raise WorkspaceError(
                "Replace the unverified local schema draft with a live capture"
            )
        if schema.pending_refresh is not None:
            raise WorkspaceError(
                "Review the changed Odoo details before preparing capture plans"
            )
        if not odoo_capture_schema_policy_is_current(schema):
            raise OdooCapturePolicyRefreshRequired(
                "Impodo needs to check the Odoo details for the current capture policy."
            )
        if not (
            schema.connection_target_hash
            and schema.read_principal_hash
            and schema.read_permission_hash
            and schema.read_context_hash
        ):
            raise WorkspaceError(
                "Refresh the authenticated Odoo schema identity before selecting records"
            )

        candidates = tuple(drafts)
        retained = tuple(current_selections)
        target_models = relationship_scope.required_capture_models
        root_models = frozenset(relationship_scope.root_models)
        schema_models = {model.name: model for model in schema.models}
        draft_models = {draft.model for draft in candidates}
        retained_models = {selection.model for selection in retained}
        if not root_models:
            raise WorkspaceError(
                "Choose at least one main Odoo record type before preparing capture plans"
            )
        if (
            len(draft_models) != len(candidates)
            or len(retained_models) != len(retained)
            or draft_models & retained_models
            or not (draft_models | retained_models).issubset(target_models)
            or (not allow_partial and draft_models | retained_models != target_models)
            or len(schema_models) != len(schema.models)
            or set(schema_models) != target_models
        ):
            raise WorkspaceError(
                "Prepare one current or guided capture plan for every selected Odoo record type"
            )
        if len(
            {
                *(draft.dataset_name for draft in candidates),
                *(selection.dataset_name for selection in retained),
            }
        ) != len(candidates) + len(retained):
            raise WorkspaceError(
                "Give each Odoo record type a different dataset name"
            )

        linked_models = frozenset(target_models - root_models)
        allowed_relationships = frozenset(
            decision.identity
            for decision in relationship_scope.decisions
            if decision.action
            in {
                OdooRelationshipCaptureAction.CAPTURE_LINKED,
                OdooRelationshipCaptureAction.PRESERVE_LINKED,
                OdooRelationshipCaptureAction.MATCH_EXISTING,
            }
        )
        created_at = datetime.now(UTC)
        selections: list[OdooCaptureSelection] = list(retained)
        for selection in retained:
            expected_role = (
                OdooCaptureRole.ROOT
                if selection.model in root_models
                else OdooCaptureRole.LINKED_ONLY
            )
            if selection.capture_role is not expected_role:
                raise WorkspaceError(
                    f"Saved capture role for {selection.model} no longer matches the relationship scope"
                )
            protected_filter_clauses = None
            if selection.protected_filter_artifact_hash is not None:
                if self.capture_filters is None:
                    raise WorkspaceError(
                        "Protected Odoo source filters are not configured"
                    )
                protected_filter_clauses = self.capture_filters.read(
                    context.project_id,
                    selection,
                )
            try:
                plan_odoo_source_capture(
                    selection,
                    schema,
                    protected_filter_clauses=protected_filter_clauses,
                    linked_models=linked_models,
                    allowed_relationships=allowed_relationships,
                    reference_models=relationship_scope.reference_models,
                    leaf_models=relationship_scope.leaf_models,
                    create_if_missing_models=(
                        relationship_scope.create_if_missing_models
                    ),
                )
            except OdooSourceCaptureConfigurationError as error:
                raise WorkspaceError(str(error)) from error
        for draft in candidates:
            expected_role = (
                OdooCaptureRole.ROOT
                if draft.model in root_models
                else OdooCaptureRole.LINKED_ONLY
            )
            if draft.capture_role is not expected_role:
                raise WorkspaceError(
                    f"Guided capture role for {draft.model} no longer matches the relationship scope"
                )
            expected_mode = _guided_capture_mode(
                draft.model,
                relationship_scope,
            )
            if draft.mode is not expected_mode:
                raise WorkspaceError(
                    f"Guided capture mode for {draft.model} no longer matches the relationship scope"
                )
            schema_model = schema_models[draft.model]
            fields_by_name = {field.name: field for field in schema_model.fields}
            active = fields_by_name.get("active")
            filter_policy = (
                (
                    OdooCaptureFilterPolicy.ACTIVE_RECORDS
                    if expected_role is OdooCaptureRole.ROOT
                    else OdooCaptureFilterPolicy.ACTIVE_AND_ARCHIVED_RECORDS
                )
                if (
                    active is not None
                    and active.type == "boolean"
                    and is_odoo_capture_filter_field(active)
                )
                else OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS
            )
            try:
                selection = OdooCaptureSelection.create(
                    selection_id=str(uuid4()),
                    version=1,
                    data_version_id=context.data_version_id,
                    dataset_name=draft.dataset_name,
                    model=draft.model,
                    field_names=draft.field_names,
                    capture_role=expected_role,
                    filter_policy=filter_policy,
                    max_rows=MAX_ODOO_CAPTURE_ROWS,
                    page_size=page_size,
                    policy_hash=schema.policy_hash,
                    connection_target_hash=schema.connection_target_hash,
                    schema_scope_hash=schema.content_hash,
                    read_principal_hash=schema.read_principal_hash,
                    read_permission_hash=schema.read_permission_hash,
                    context_hash=schema.read_context_hash,
                    created_at=created_at,
                    created_by=actor.identity.display_name,
                )
                plan_odoo_source_capture(
                    selection,
                    schema,
                    linked_models=linked_models,
                    allowed_relationships=allowed_relationships,
                    reference_models=relationship_scope.reference_models,
                    leaf_models=relationship_scope.leaf_models,
                    create_if_missing_models=(
                        relationship_scope.create_if_missing_models
                    ),
                )
            except (
                OdooCaptureContractError,
                OdooSourceCaptureConfigurationError,
            ) as error:
                raise WorkspaceError(str(error)) from error
            selections.append(selection)
        try:
            return require_consistent_odoo_capture_selection_set(
                tuple(selections)
            )
        except OdooCaptureContractError as error:
            raise WorkspaceError(str(error)) from error

    def rebuild_odoo_capture_selections(
        self,
        workspace_id: str,
        *,
        schema: OdooSchemaCatalog,
        relationship_scope: OdooRelationshipScope,
        previous_selections: tuple[OdooCaptureSelection, ...],
        actor: Actor,
    ) -> tuple[OdooCaptureSelection, ...]:
        """Reprepare saved choices against freshly verified source metadata."""
        context = self.authorization.require(
            actor, Capability.SOURCE_SELECT, workspace_id=workspace_id,
        )
        rebuilt = []
        for previous in previous_selections:
            clauses = previous.filter_clauses
            artifact_hash = None
            if previous.protected_filter_artifact_hash is not None:
                if self.capture_filters is None:
                    raise WorkspaceError("Protected Odoo source filters are not configured")
                clauses = self.capture_filters.read(context.project_id, previous)
            if clauses:
                if self.capture_filters is None:
                    raise WorkspaceError("Protected Odoo source filters are not configured")
                artifact_hash = self.capture_filters.put(
                    context.project_id,
                    selection_id=previous.selection_id,
                    version=previous.version + 1,
                    data_version_id=previous.data_version_id,
                    clauses=clauses,
                )
            rebuilt.append(OdooCaptureSelection.create(
                selection_id=previous.selection_id,
                version=previous.version + 1,
                data_version_id=previous.data_version_id,
                dataset_name=previous.dataset_name,
                model=previous.model,
                field_names=previous.field_names,
                protected_filter_artifact_hash=artifact_hash,
                capture_role=previous.capture_role,
                filter_policy=previous.filter_policy,
                max_rows=previous.max_rows,
                page_size=previous.page_size,
                policy_hash=schema.policy_hash,
                connection_target_hash=schema.connection_target_hash,
                schema_scope_hash=schema.content_hash,
                read_principal_hash=schema.read_principal_hash,
                read_permission_hash=schema.read_permission_hash,
                context_hash=schema.read_context_hash,
                created_at=datetime.now(UTC),
                created_by=actor.identity.display_name,
            ))
        if not rebuilt:
            return ()
        return self.build_guided_odoo_capture_selections(
            workspace_id, drafts=(), schema=schema,
            relationship_scope=relationship_scope,
            current_selections=rebuilt, actor=actor, allow_partial=True,
        )

    def build_discovery_omission_selections(
        self,
        workspace_id: str,
        *,
        selections: tuple[OdooCaptureSelection, ...],
        links: tuple[OdooDiscoveryLink, ...],
        actor: Actor,
    ) -> tuple[OdooCaptureSelection, ...]:
        """Rebind the reviewed exact optional link exceptions to new plan revisions.

        The caller must supply links admitted by the current failed assessment.
        Only immutable candidates are stored here. The caller atomically
        publishes the complete set with the original checked schema and scope.
        """
        context = self.authorization.require(actor, Capability.SOURCE_SELECT, workspace_id=workspace_id)
        if self.capture_filters is None:
            raise WorkspaceError("Protected Odoo link choices are not configured")
        by_model = {item.model for item in selections}
        if not links or any(link.source_model not in by_model for link in links):
            raise WorkspaceError("The reviewed unavailable links do not match the current capture plans")
        revised = []
        for selection in selections:
            additions = tuple(link for link in links if link.source_model == selection.model)
            if not additions:
                revised.append(selection)
                continue
            prior = self.capture_filters.read_discovery_omissions(context.project_id, selection)
            omissions = tuple(sorted({*prior, *additions}))
            filter_hash = selection.protected_filter_artifact_hash
            version = selection.version + 1
            if filter_hash is not None:
                filter_hash = self.capture_filters.put(
                    context.project_id, selection_id=selection.selection_id, version=version,
                    data_version_id=selection.data_version_id, clauses=self.capture_filters.read(context.project_id, selection),
                )
            omission_hash = self.capture_filters.put_discovery_omissions(
                context.project_id, selection_id=selection.selection_id, version=version,
                data_version_id=selection.data_version_id, links=omissions,
            )
            revised.append(replace(
                selection, version=version, contract_version=DISCOVERY_OMISSION_CONTRACT_VERSION,
                protected_filter_artifact_hash=filter_hash, protected_discovery_omission_hash=omission_hash,
                discovery_omission_count=len(omissions), content_hash="", _calculate_content_hash=True,
                created_at=datetime.now(UTC), created_by=actor.identity.display_name,
            ))
        return require_consistent_odoo_capture_selection_set(tuple(revised))

    def define_odoo_capture_selection(
        self,
        workspace_id: str,
        *,
        dataset_name: str,
        model: str,
        field_names: Iterable[str],
        include_archived: bool,
        page_size: int | str,
        filter_field: str = "",
        filter_value: str = "",
        filter_operator: str = "",
        additional_filters: tuple[tuple[str, str, str], ...] = (),
        remove_filter: bool = False,
        linked_only: bool = False,
        actor: Actor,
    ) -> OdooCaptureSelection:
        """Save a closed, bounded capture plan without contacting Odoo."""

        context = self.authorization.require(
            actor,
            Capability.SOURCE_SELECT,
            workspace_id=workspace_id,
        )
        if not isinstance(remove_filter, bool):
            raise WorkspaceError("Odoo source filter choice is invalid")
        if not isinstance(linked_only, bool):
            raise WorkspaceError("Odoo linked capture choice is invalid")
        workspace_state = self.workspace_states.get(workspace_id)
        if workspace_state.status is not WorkspaceStatus.REGISTERED:
            raise WorkspaceError(
                "Register the project before selecting Odoo source records"
            )
        if workspace_state.source_mode is not SourceMode.ODOO:
            raise WorkspaceError(
                "Odoo capture selections are available only for Odoo-source projects"
            )
        if self.schemas is None:
            raise WorkspaceError("Odoo capture schema access is not configured")
        schema = self.schemas.get_odoo_schema_catalog(workspace_id)
        if schema is None:
            raise WorkspaceError(
                "Capture the eligible Odoo fields before selecting records"
            )
        if schema.origin is not SchemaOrigin.LIVE_API:
            raise WorkspaceError(
                "Replace the unverified local schema draft with a live capture"
            )
        if not odoo_capture_schema_policy_is_current(schema):
            raise OdooCapturePolicyRefreshRequired(
                "Impodo needs to check the Odoo details for the current capture policy."
            )
        if not (
            schema.connection_target_hash
            and schema.read_principal_hash
            and schema.read_permission_hash
            and schema.read_context_hash
        ):
            raise WorkspaceError(
                "Refresh the authenticated Odoo schema identity before selecting records"
            )
        relationship_scope = (
            self.workspace_states.get_current_odoo_relationship_scope(
                workspace_id
            )
        )
        if relationship_scope is not None:
            if model not in relationship_scope.required_capture_models:
                raise WorkspaceError(
                    "Choose one record type from the reviewed relationship scope"
                )
            capture_linked_only = model not in relationship_scope.root_models
        else:
            # Compatibility for pre-relationship-scope workspaces. New guided
            # workspaces always derive this role from their reviewed scope.
            capture_linked_only = linked_only
        schema_model = next(
            (item for item in schema.models if item.name == model),
            None,
        )
        if schema_model is None:
            raise WorkspaceError(
                "Choose one model from the current captured Odoo schema"
            )
        fields_by_name = {item.name: item for item in schema_model.fields}
        normalized_fields = tuple(sorted(dict.fromkeys(field_names)))
        if not normalized_fields:
            raise WorkspaceError("Choose at least one Odoo source field")
        unsupported = next(
            (
                name
                for name in normalized_fields
                if name not in fields_by_name
                or not is_odoo_capture_value_field(fields_by_name.get(name))
                or name in {"id", "write_date"}
            ),
            None,
        )
        if unsupported is not None:
            raise WorkspaceError(
                f"Odoo field {unsupported} is not eligible for bounded source capture"
            )
        try:
            parsed_page_size = int(page_size)
        except (TypeError, ValueError) as error:
            raise WorkspaceError(
                "Odoo capture batch size must be a whole number"
            ) from error
        if str(page_size).strip() != str(parsed_page_size):
            raise WorkspaceError("Odoo capture batch size must be a whole number")
        if parsed_page_size not in ODOO_CAPTURE_PAGE_SIZES:
            raise WorkspaceError(
                "Odoo capture batch size must be 10, 100, or 500 records"
            )
        clauses = _capture_filter_clauses(
            ((filter_field, filter_operator, filter_value), *additional_filters),
            fields_by_name,
            schema.policy_hash,
        )
        if remove_filter and clauses:
            raise WorkspaceError("Choose either a replacement root filter or remove the saved filter")
        if capture_linked_only and clauses:
            raise WorkspaceError("Linked-only records use source relationships, not a root filter")
        if clauses and self.capture_filters is None:
            raise WorkspaceError("Protected Odoo source filters are not configured")
        current_selections = self.sources.get_current_odoo_capture_selections(
            workspace_id
        )
        current = next(
            (item for item in current_selections if item.model == model),
            None,
        )
        if (
            capture_linked_only
            and current is not None
            and (current.protected_filter_artifact_hash or current.filter_clauses)
            and not remove_filter
        ):
            raise WorkspaceError(
                "Remove the saved root filter before changing this plan to linked-only"
            )
        if (
            not clauses
            and not remove_filter
            and not capture_linked_only
            and current is not None
        ):
            if current.protected_filter_artifact_hash is not None:
                if self.capture_filters is None:
                    raise WorkspaceError("Protected Odoo source filters are not configured")
                clauses = self.capture_filters.read(context.project_id, current)
            else:
                clauses = current.filter_clauses
        duplicate_dataset = next(
            (
                item
                for item in current_selections
                if item.model != model and item.dataset_name == dataset_name.strip()
            ),
            None,
        )
        if duplicate_dataset is not None:
            raise WorkspaceError(
                "Give each Odoo record type a different dataset name"
            )
        try:
            selection = OdooCaptureSelection.create(
                selection_id=(current.selection_id if current else str(uuid4())),
                version=(current.version + 1 if current else 1),
                data_version_id=context.data_version_id,
                dataset_name=dataset_name.strip(),
                model=model,
                field_names=normalized_fields,
                filter_clauses=clauses,
                capture_role=(
                    OdooCaptureRole.LINKED_ONLY
                    if capture_linked_only else OdooCaptureRole.ROOT
                ),
                filter_policy=(
                    (
                        OdooCaptureFilterPolicy.ACTIVE_AND_ARCHIVED_RECORDS
                        if include_archived or capture_linked_only
                        else OdooCaptureFilterPolicy.ACTIVE_RECORDS
                    )
                    if (
                        fields_by_name.get("active") is not None
                        and fields_by_name["active"].type == "boolean"
                        and is_odoo_capture_filter_field(fields_by_name["active"])
                    )
                    else OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS
                ),
                max_rows=MAX_ODOO_CAPTURE_ROWS,
                page_size=parsed_page_size,
                policy_hash=schema.policy_hash,
                connection_target_hash=schema.connection_target_hash,
                schema_scope_hash=schema.content_hash,
                read_principal_hash=schema.read_principal_hash,
                read_permission_hash=schema.read_permission_hash,
                context_hash=schema.read_context_hash,
                created_at=datetime.now(UTC),
                created_by=actor.identity.display_name,
            )
        except OdooCaptureContractError as error:
            raise WorkspaceError(str(error)) from error
        try:
            plan_odoo_source_capture(
                selection,
                schema,
                linked_models=(
                    relationship_scope.required_capture_models
                    - frozenset(relationship_scope.root_models)
                    if relationship_scope is not None
                    else frozenset()
                ),
                allowed_relationships=(
                    frozenset(
                        decision.identity
                        for decision in relationship_scope.decisions
                        if decision.action
                        in {
                            OdooRelationshipCaptureAction.CAPTURE_LINKED,
                            OdooRelationshipCaptureAction.PRESERVE_LINKED,
                            OdooRelationshipCaptureAction.MATCH_EXISTING,
                        }
                    )
                    if relationship_scope is not None
                    else frozenset()
                ),
                reference_models=(
                    relationship_scope.reference_models
                    if relationship_scope is not None
                    else frozenset()
                ),
                leaf_models=(
                    relationship_scope.leaf_models
                    if relationship_scope is not None
                    else frozenset()
                ),
                create_if_missing_models=(
                    relationship_scope.create_if_missing_models
                    if relationship_scope is not None
                    else frozenset()
                ),
            )
        except OdooSourceCaptureConfigurationError as error:
            raise WorkspaceError(str(error)) from error
        if clauses:
            if self.capture_filters is None:
                raise WorkspaceError("Protected Odoo source filters are not configured")
            try:
                artifact_hash = self.capture_filters.put(
                    context.project_id,
                    selection_id=selection.selection_id,
                    version=selection.version,
                    data_version_id=selection.data_version_id,
                    clauses=clauses,
                )
                selection = OdooCaptureSelection.create(
                    selection_id=selection.selection_id,
                    version=selection.version,
                    data_version_id=selection.data_version_id,
                    dataset_name=selection.dataset_name,
                    model=selection.model,
                    field_names=selection.field_names,
                    capture_role=selection.capture_role,
                    filter_policy=selection.filter_policy,
                    max_rows=selection.max_rows,
                    page_size=selection.page_size,
                    policy_hash=selection.policy_hash,
                    protected_filter_artifact_hash=artifact_hash,
                    connection_target_hash=selection.connection_target_hash,
                    schema_scope_hash=selection.schema_scope_hash,
                    read_principal_hash=selection.read_principal_hash,
                    read_permission_hash=selection.read_permission_hash,
                    context_hash=selection.context_hash,
                    created_at=selection.created_at,
                    created_by=selection.created_by,
                )
            except (OdooCaptureContractError, WorkspaceError) as error:
                raise WorkspaceError(str(error)) from error
        if current is not None and current.protected_discovery_omission_hash is not None and current.schema_scope_hash == selection.schema_scope_hash:
            if self.capture_filters is None:
                raise WorkspaceError("Protected Odoo link choices are not configured")
            omissions = self.capture_filters.read_discovery_omissions(context.project_id, current)
            omission_hash = self.capture_filters.put_discovery_omissions(
                context.project_id, selection_id=selection.selection_id, version=selection.version,
                data_version_id=selection.data_version_id, links=omissions,
            )
            selection = replace(
                selection, contract_version=DISCOVERY_OMISSION_CONTRACT_VERSION,
                protected_discovery_omission_hash=omission_hash, discovery_omission_count=len(omissions),
                content_hash="", _calculate_content_hash=True,
            )
        self.sources.save_odoo_capture_selection(
            workspace_id,
            selection,
            actor=actor,
        )
        return selection

    def confirm_source(
        self,
        workspace_id: str,
        file_id: str,
        *,
        selected_table_keys: Iterable[str],
        warnings_acknowledged: bool,
        actor: Actor,
    ) -> SourceConfiguration:
        """Confirm selected tables and acknowledged warnings for one catalog.

        Blocking header problems cannot be acknowledged. Any repository update
        invalidates the older frozen selection and dependent active evidence.
        """

        self.authorization.require(
            actor,
            Capability.SOURCE_CONFIGURE,
            workspace_id=workspace_id,
        )
        catalog = _catalog(self.sources, workspace_id, file_id)
        selected = tuple(dict.fromkeys(selected_table_keys))
        available = {table.table_key: table for table in catalog.tables}
        if not selected or any(key not in available for key in selected):
            raise WorkspaceError("Select at least one available source table")
        selected_tables = tuple(available[key] for key in selected)
        selected_keys = set(selected)
        overlapping = next(
            (
                table
                for table in selected_tables
                if table.kind == "NAMED_TABLE"
                and f"sheet:{table.worksheet_name}" in selected_keys
            ),
            None,
        )
        if overlapping is not None:
            raise WorkspaceError(
                f"Choose either worksheet {overlapping.worksheet_name!r} or its "
                "Excel tables, not both"
            )
        unsafe_cell_problem = next(
            (
                problem
                for table in selected_tables
                if (problem := _unsafe_cell_problem(catalog, table)) is not None
            ),
            None,
        )
        if unsafe_cell_problem is not None:
            raise WorkspaceError(unsafe_cell_problem)
        blocking_header_problem = next(
            (
                problem
                for table in selected_tables
                if (
                    problem := _blocking_header_problem(catalog, table)
                ) is not None
            ),
            None,
        )
        if blocking_header_problem is not None:
            raise WorkspaceError(blocking_header_problem)
        warnings = [
            *catalog.warnings,
            *(
                warning
                for table in selected_tables
                for warning in table.warnings
            ),
        ]
        if warnings and not warnings_acknowledged:
            raise WorkspaceError(
                "Acknowledge source warnings before confirmation"
            )
        configuration = SourceConfiguration(
            file_id=file_id,
            source_sha256=catalog.source_sha256,
            catalog_hash=catalog.content_hash,
            encoding=catalog.encoding,
            delimiter=catalog.delimiter,
            selected_table_keys=selected,
            warnings_acknowledged=warnings_acknowledged,
            confirmed_at=datetime.now(UTC),
            confirmed_by=actor.identity.display_name,
        )
        self.sources.save_source_configuration(
            workspace_id,
            configuration,
            actor=actor,
        )
        return configuration

    def freeze_selection(
        self,
        workspace_id: str,
        *,
        dataset_names: Mapping[tuple[str, str], str],
        actor: Actor,
    ) -> SourceSelection:
        """Serialize snapshot publication and pointer advancement per process."""

        with self._snapshot_lock:
            return self._freeze_selection_locked(
                workspace_id,
                dataset_names=dataset_names,
                actor=actor,
            )

    def _freeze_selection_locked(
        self,
        workspace_id: str,
        *,
        dataset_names: Mapping[tuple[str, str], str],
        actor: Actor,
    ) -> SourceSelection:
        """Freeze all confirmed tables as one versioned logical selection.

        Dataset names must be unique stable identifiers. Every dataset retains
        the source/catalog hashes and stable ordinal-based column keys required
        to detect later replacement or reinterpretation.
        """

        prepared = self._run_local(
            lambda: self._capture_file_selection(workspace_id, actor)
        )
        context = prepared.access
        workspace_state = prepared.workspace
        catalogs = {
            catalog.file_id: catalog
            for catalog in prepared.catalogs
        }
        configurations = prepared.configurations
        if len(configurations) != len(workspace_state.source_files):
            raise WorkspaceError(
                "Confirm every source file before freezing datasets"
            )
        datasets: list[SourceDataset] = []
        used_names: set[str] = set()
        for configuration in configurations:
            catalog = catalogs.get(configuration.file_id)
            if (
                catalog is None
                or catalog.content_hash != configuration.catalog_hash
            ):
                raise WorkspaceError(
                    "Source confirmation is stale; confirm it again"
                )
            tables = {table.table_key: table for table in catalog.tables}
            for table_key in configuration.selected_table_keys:
                table = tables[table_key]
                name = dataset_names.get(
                    (catalog.file_id, table_key),
                    "",
                ).strip()
                violations = _dataset_name_violations(name)
                if violations:
                    raise WorkspaceError(
                        "Name shown in Impodo is not accepted: "
                        + " ".join(violations)
                    )
                if name in used_names:
                    raise WorkspaceError(
                        f'Name shown in Impodo "{name}" is already used. '
                        "Give each table a different name."
                    )
                used_names.add(name)
                datasets.append(
                    SourceDataset(
                        dataset_id=_dataset_key(
                            catalog.file_id,
                            table.table_key,
                        ),
                        name=name,
                        source=FileSourceBinding(
                            file_id=catalog.file_id,
                            table_key=table.table_key,
                            source_sha256=catalog.source_sha256,
                            catalog_hash=catalog.content_hash,
                            encoding=catalog.encoding,
                            delimiter=catalog.delimiter,
                            header_row=table.header_row or 1,
                        ),
                        row_count=table.row_count,
                        columns=tuple(
                            SourceDatasetColumn(
                                ordinal=column.ordinal,
                                source_name=column.name,
                                stable_key=_column_key(
                                    column.ordinal,
                                    column.name,
                                ),
                                candidate_type=column.candidate_type,
                            )
                            for column in table.columns
                        ),
                    )
                )
        if not datasets:
            raise WorkspaceError("Select at least one source dataset")
        previous = prepared.previous
        dataset_set = tuple(datasets)
        if (
            previous is not None
            and previous.data_version_id == context.data_version_id
            and previous.datasets == dataset_set
        ):
            # Finalizing an unchanged selection is an idempotent read.  In
            # particular, do not republish snapshots: their persisted hashes
            # already bind the immutable source bytes and are intentionally
            # reused by the DataVersion package and preparation workers.
            return previous
        version = previous.version + 1 if previous else 1
        content = {
            "contract_version": WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION,
            "data_version_id": context.data_version_id,
            "version": version,
            "datasets": [item.to_dict() for item in dataset_set],
        }
        selection = SourceSelection(
            selection_id=str(uuid4()),
            version=version,
            data_version_id=context.data_version_id,
            created_at=datetime.now(UTC),
            created_by=actor.identity.display_name,
            datasets=dataset_set,
            content_hash=content_hash(content),
        )
        if self.snapshot_publisher is None or self.artifacts is None:
            # Pure service tests keep the filesystem boundary absent. Production
            # composition always supplies it and therefore always publishes
            # snapshots before advancing the frozen-selection pointer.
            self._run_local(
                lambda: self._publish_file_selection(
                    prepared, selection, (), actor=actor,
                )
            )
            return selection

        source_files = {item.file_id: item for item in workspace_state.source_files}
        snapshots: list[SourceSnapshot] = []
        try:
            for dataset in selection.datasets:
                binding = require_file_source(dataset.source)
                catalog = catalogs.get(binding.file_id)
                source_file = source_files.get(binding.file_id)
                if catalog is None or source_file is None:
                    raise WorkspaceError("Frozen source evidence is incomplete")
                snapshots.append(
                    self.snapshot_publisher.publish(
                        workspace_state,
                        selection,
                        dataset,
                        catalog,
                        source_file,
                    ).snapshot
                )
            self._run_local(
                lambda: self._publish_file_selection(
                    prepared, selection, tuple(snapshots), actor=actor,
                )
            )
        except WorkspaceError:
            self._cleanup_snapshot_orphans(
                workspace_id,
                context.data_version_id,
            )
            raise
        except (ArtifactStoreError, SourceLoadError, OSError) as error:
            self._cleanup_snapshot_orphans(
                workspace_id,
                context.data_version_id,
            )
            raise WorkspaceError(
                "Impodo could not create the immutable source snapshot: "
                f"{error}"
            ) from error
        except Exception as error:
            self._cleanup_snapshot_orphans(
                workspace_id,
                context.data_version_id,
            )
            raise WorkspaceError(
                "Impodo could not publish the immutable source snapshot"
            ) from error
        self._cleanup_snapshot_orphans(
            workspace_id,
            context.data_version_id,
        )
        return selection

    def _capture_file_selection(
        self,
        workspace_id: str,
        actor: Actor,
    ) -> _FileSelectionInput:
        """Capture confirmed source inputs within one local database operation."""

        access = self.authorization.require(
            actor,
            Capability.SOURCE_SELECT,
            workspace_id=workspace_id,
        )
        workspace = self.workspace_states.get(workspace_id)
        if workspace.status is not WorkspaceStatus.REGISTERED:
            raise WorkspaceError("Register the project before selecting datasets")
        return _FileSelectionInput(
            access=access,
            workspace=workspace,
            catalogs=self.sources.get_source_catalogs(workspace_id),
            configurations=self.sources.get_source_configurations(workspace_id),
            previous=self.sources.get_source_selection(workspace_id),
        )

    def _publish_file_selection(
        self,
        prepared: _FileSelectionInput,
        selection: SourceSelection,
        snapshots: tuple[SourceSnapshot, ...],
        *,
        actor: Actor,
    ) -> None:
        """Reject changed source inputs before atomically advancing pointers."""

        workspace_id = prepared.workspace.workspace_id
        if self._capture_file_selection(workspace_id, actor) != prepared:
            raise WorkspaceError(
                "The source files or table choices changed while their snapshots "
                "were being created. Reload Source data and confirm the current "
                "table choices again."
            )
        if snapshots:
            self.sources.publish_source_selection_with_snapshots(
                workspace_id, selection, snapshots, actor=actor,
            )
        else:
            self.sources.save_source_selection(
                workspace_id, selection, actor=actor,
            )

    def _cleanup_snapshot_orphans(
        self,
        workspace_id: str,
        data_version_id: str,
    ) -> None:
        artifacts = self.artifacts
        if artifacts is None:
            raise RuntimeError("Source snapshot cleanup requires an artifact store")
        referenced = self._run_local(
            lambda: self.sources.source_snapshot_storage_keys(workspace_id)
        )
        artifacts.cleanup_source_snapshots(data_version_id, referenced)


def _guided_capture_mode(
    model: str,
    relationship_scope: OdooRelationshipScope,
) -> GuidedOdooCaptureMode:
    """Return the only guided capture mode allowed by reviewed scope intent."""

    if (
        model in relationship_scope.root_models
        or model in relationship_scope.expanding_models
    ):
        return GuidedOdooCaptureMode.FULL
    reference = model in relationship_scope.reference_models
    create_if_missing = model in relationship_scope.create_if_missing_models
    if reference and create_if_missing:
        raise WorkspaceError(
            f"Relationship scope for {model} has conflicting capture modes"
        )
    if reference:
        return GuidedOdooCaptureMode.IDENTITY_ONLY
    if create_if_missing:
        return GuidedOdooCaptureMode.MINIMUM_CREATE
    raise WorkspaceError(
        f"Relationship scope for {model} does not define a guided capture mode"
    )


def _unsafe_cell_problem(
    catalog: SourceFileCatalog,
    table: SourceTableCatalog,
) -> str | None:
    """Explain non-passive spreadsheet cells before they can be confirmed."""

    if table.formula_cell_count:
        kind = "Excel formula"
        count = table.formula_cell_count
        cell = table.first_formula_cell
        column = table.first_formula_column
    elif table.error_cell_count:
        kind = "Excel error"
        count = table.error_cell_count
        cell = table.first_error_cell
        column = table.first_error_column
    else:
        return None

    sheet = table.worksheet_name
    detail = f' in "{column}"' if column else ""
    if cell and sheet:
        detail += f" at {sheet}!{cell}"
    noun = "cell" if count == 1 else "cells"
    return (
        f'{kind} found{detail} in {catalog.display_name}. '
        f"This table contains {count} unsupported {noun}. Remove the formulas "
        "or errors, or replace them with fixed values before including this table."
    )


def _blocking_header_problem(
    catalog: SourceFileCatalog,
    table: SourceTableCatalog,
) -> str | None:
    """Explain source-header defects before dataset freezing begins."""

    location = f"Source file {catalog.display_name!r}"
    if table.worksheet_name:
        location += f", sheet {table.worksheet_name!r}"
    for warning in table.warnings:
        lowered = warning.casefold()
        if "data row(s) contain cells beyond the candidate header" in lowered:
            coordinate = re.search(
                r"first value is at ([A-Z]+)(\d+)",
                warning,
            )
            if coordinate is not None and table.header_row is not None:
                column = coordinate.group(1)
                header_cell = f"{column}{table.header_row}"
                return (
                    f"{location} has data in column {column}, but header cell "
                    f"{header_cell} is empty. Add a name in {header_cell}, or "
                    f"remove the unexpected data from column {column}, then "
                    "update the preview."
                )
            return (
                f"{location} has data in one or more columns without headers. "
                "Add a name to each populated column, or remove the unexpected "
                "data, then update the preview."
            )
        if "empty candidate header" in lowered:
            column_number = re.search(r"column (\d+)", warning, re.IGNORECASE)
            if (
                column_number is not None
                and table.worksheet_name
                and table.header_row is not None
            ):
                column = _xlsx_column_name(int(column_number.group(1)))
                header_cell = f"{column}{table.header_row}"
                return (
                    f"{location} has an empty column header at {header_cell}. "
                    f"Add a name in {header_cell}, or remove the column if it "
                    "is unused, then update the preview."
                )
            return (
                f"{location} has an empty column header. Add a name to every "
                "column before confirming this table."
            )
        if "duplicate candidate header" in lowered:
            return (
                f"{location} has duplicate column names. Give every column a "
                "different name, then update the preview."
            )
    return None


def _xlsx_column_name(column_number: int) -> str:
    """Return the familiar Excel label for a one-based column number."""

    letters = ""
    current = column_number
    while current:
        current, remainder = divmod(current - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _catalog(
    repository: SourceWorkspaceRepository,
    workspace_id: str,
    file_id: str,
) -> SourceFileCatalog:
    try:
        return next(
            catalog
            for catalog in repository.get_source_catalogs(workspace_id)
            if catalog.file_id == file_id
        )
    except StopIteration as error:
        raise SourceInspectionError(
            "Inspect the source file before configuring it"
        ) from error


def _column_key(ordinal: int, name: str) -> str:
    """Derive a stable mapping key from column position plus its source name."""

    digest = sha256(name.encode("utf-8")).hexdigest()[:12]
    return f"column:{ordinal}:{digest}"


def _dataset_key(file_id: str, table_key: str) -> str:
    """Derive a stable dataset identity from registered file and table keys."""

    digest = sha256(f"{file_id}\0{table_key}".encode()).hexdigest()
    return f"dataset:{digest[:24]}"
