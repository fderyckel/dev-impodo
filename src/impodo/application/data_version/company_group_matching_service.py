"""Orchestrate read-only company matching through the shared transfer engine.

All per-company plans and protected identity evidence are provisional until
source reconciliation, destination access checks, and the final local authority
fence complete. No ordinary or child plan is published, and no write is admitted.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationMatchingAdmissionService,
)
from impodo.application.data_version.company_destination_gateway import (
    CompanyDestinationMatchingGateway,
    CompanyDestinationMatchingSession,
)
from impodo.application.data_version.company_group_direct_create import (
    qualify_direct_create_models,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftAuthority,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyContextMatchEvidence,
    CompanyGroupIdentityCandidate,
    CompanyGroupIdentityService,
)
from impodo.application.data_version.company_group_operation_ownership import (
    CompanyGroupOperationOwnershipCandidate,
    build_company_group_operation_ownership,
)
from impodo.application.data_version.company_group_order_review import (
    CompanyGroupOrderCandidate,
    build_company_group_order_candidate,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewCandidate,
    build_company_group_review_candidate,
)
from impodo.application.destination_matching_service import (
    DestinationMatchingService,
    DestinationMatchKeyChoice,
)
from impodo.domain.odoo.company_destination_values import CompanyDestinationScalarRecord
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.contracts import (
    MetadataRequest,
    MetadataSnapshot,
    RecordRequest,
    RecordSnapshot,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
)
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationMatchIdentityEvidence,
)
from impodo.domain.workspace.workbench import WorkspaceState

CompanyDestinationGatewayFactory = Callable[
    [WorkspaceState, str, CancellationProbe | None], CompanyDestinationMatchingGateway
]


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupMatchingResult:
    """Protected candidate and exact local-group match plans, not approval."""

    candidate: CompanyGroupIdentityCandidate
    matches: tuple[CompanyContextMatchEvidence, ...] = field(repr=False)
    order: CompanyGroupOrderCandidate
    review: CompanyGroupReviewCandidate
    ownership: CompanyGroupOperationOwnershipCandidate


class CompanyGroupMatchingService:
    """Coordinate the independently verified singleton reads and group reconciliation."""

    def __init__(
        self,
        admission: CompanyDestinationMatchingAdmissionService,
        gateway_factory: CompanyDestinationGatewayFactory,
        identity: CompanyGroupIdentityService,
    ) -> None:
        self._admission = admission
        self._gateway_factory = gateway_factory
        self._identity = identity

    def check(
        self,
        *,
        actor: Actor,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        choices: Sequence[DestinationMatchKeyChoice],
        cancellation: CancellationProbe | None = None,
        expected_authority: CompanyGroupDraftAuthority | None = None,
    ) -> CompanyGroupMatchingResult:
        """Read exactly the selected companies, then fence the complete candidate."""
        require_not_cancelled(cancellation)
        choices = tuple(choices)
        admitted = self._admission.admit(inputs, mapping, actor=actor)
        # An exact historical DRAFT is an additional fence, never an
        # alternative to the live admission. Reuse this same local authority
        # read instead of making its caller repeat it before any remote I/O.
        if expected_authority is not None and (
            expected_authority != CompanyGroupDraftAuthority.from_admission(
                admitted, odoo_major=mapping.destination_choice.selected.odoo_major
            )
        ):
            raise MigrationConflictError("Company DRAFT destination authority changed")
        # Resolve all matching inputs and reviewed choices before any Odoo
        # traffic. Different company views still use one reviewed key policy.
        if tuple(item.context_hash for item in inputs.contexts) != tuple(
            item.source.context_hash for item in mapping.contexts
        ):
            raise MigrationFoundationError("Company matching context mapping changed")
        for model in inputs.projection.models:
            mapping.require_model(model)
        for source in inputs.contexts:
            require_not_cancelled(cancellation)
            source.require_matching_choices(choices)
        require_not_cancelled(cancellation)
        gateway = self._gateway_factory(
            admitted.workspace, admitted.credential.secret, cancellation
        )
        gateway.recheck_company_choice(mapping)
        model_names = tuple(
            sorted(model.manifest.model for model in inputs.projection.models)
        )
        matches = []
        for context in mapping.contexts:
            require_not_cancelled(cancellation)
            source = inputs.context_for(context.source.context_hash)
            session = gateway.begin_context(mapping, context, model_names)
            identity = session.read_identity
            context.require_read_identity(identity, model_names)
            # The destination verification is the actual admitted state. Only
            # the reviewed operation company is projected transiently; neither
            # the persisted workspace nor its verification is rewritten.
            workspace = replace(
                admitted.workspace, destination_company=context.destination_company
            )
            evidence: list[DestinationMatchIdentityEvidence] = []
            snapshots: list[tuple[str, str]] = []
            last_metadata: list[MetadataSnapshot] = []
            exact_reader = session.reader

            def retain_metadata(
                state: WorkspaceState, secret: str,
                metadata_requests: tuple[MetadataRequest, ...],
                record_requests: tuple[RecordRequest, ...],
                /, native_reader=exact_reader, retained_metadata=last_metadata,
            ) -> tuple[MetadataSnapshot, RecordSnapshot]:
                metadata, records = native_reader(state, secret, metadata_requests, record_requests)
                retained_metadata[:] = [metadata]
                return metadata, records

            plan = DestinationMatchingService(source.source_values).check(
                workspace,
                source.selection,
                source.schema,
                choices,
                api_key=admitted.credential.secret,
                credential_binding_hash=admitted.credential.binding_hash,
                read_identity=identity,
                reader=retain_metadata,
                recorded_by=actor.identity.display_name,
                source_origins=source.source_origins,
                relationship_scope=source.relationship_scope,
                identity_evidence_sink=evidence.append,
                semantic_snapshot_sink=snapshots.append,
            )
            if len(evidence) != 1 or len(snapshots) != 1 or len(last_metadata) != 1:
                raise MigrationFoundationError(
                    "Company matching evidence is incomplete"
                )
            scalar_records = _read_matched_values(session, inputs, evidence[0], cancellation)
            require_not_cancelled(cancellation)
            final_identity = session.finish()
            context.require_read_identity(
                final_identity, model_names, previous=identity
            )
            capabilities = qualify_direct_create_models(
                source, inputs.projection.models, plan, last_metadata[0], snapshots[0][0],
            ) if any(item.destination_create_key_count for item in plan.model_matches) else ()
            matches.append(
                CompanyContextMatchEvidence(
                    context.source.context_hash,
                    plan,
                    evidence[0],
                    identity,
                    final_identity,
                    scalar_records,
                    snapshots[0],
                    capabilities,
                    last_metadata[0] if capabilities else None,
                )
            )
        require_not_cancelled(cancellation)
        # Reauthenticate the immutable source once after every destination
        # context read; this does not open the source Odoo connection.
        candidate = self._identity.reconcile(
            inputs.source_workspace_id,
            actor=actor,
            inputs=inputs,
            mapping=mapping,
            matches=matches,
            cancellation=cancellation,
        )
        order = build_company_group_order_candidate(
            inputs, mapping, candidate, matches, cancellation=cancellation
        )
        review = build_company_group_review_candidate(candidate, matches, order, cancellation=cancellation)
        ownership = build_company_group_operation_ownership(
            inputs, mapping, candidate, review, matches, cancellation=cancellation
        )
        require_not_cancelled(cancellation)
        gateway.recheck_company_choice(mapping)
        require_not_cancelled(cancellation)
        self._admission.assert_current(admitted, actor=actor)
        require_not_cancelled(cancellation)
        return CompanyGroupMatchingResult(candidate, tuple(matches), order, review, ownership)


def _read_matched_values(
    session: CompanyDestinationMatchingSession,
    inputs: CompanyContextMatchingInputs,
    evidence: DestinationMatchIdentityEvidence,
    cancellation: CancellationProbe | None,
) -> tuple[CompanyDestinationScalarRecord, ...]:
    """Read capture fields only for unique actual target IDs before closing the fence."""
    models = {model.manifest.dataset_id: model for model in inputs.projection.models}
    if {item.dataset_id for item in evidence.models} != set(models):
        raise MigrationFoundationError("Company matching comparison model set changed")
    values = []
    for item in evidence.models:
        require_not_cancelled(cancellation)
        model = models[item.dataset_id]
        if item.model != model.manifest.model:
            raise MigrationFoundationError("Company matching comparison model changed")
        ids = tuple(sorted({row.target_id for row in item.rows if row.target_id is not None}))
        if ids:
            values.extend(session.read_scalar_values(model, ids))
    return tuple(values)
