"""Prepare exact direct-company-owned create intent without native authority.

A native UNIQUE key and explicit retained single-owner membership are required.
The resulting digest commits the shared compiler's prospective row intents but
never reserves child roots, approves a load or admits creation. Shared/root
membership and all additional relationship/default providers remain outside
this initial preparation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from impodo.application.data_version.company_group_child_contracts import (
    company_child_owner_id,
)
from impodo.domain.execution_snapshot import FieldIntent
from impodo.domain.odoo.company import odoo_company_context_hash
from impodo.domain.odoo.company_group_membership_review import CompanyMembershipKind
from impodo.domain.odoo.company_group_review_decisions import CompanyLogicalReviewStatus
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo.contracts import metadata_snapshot_payload
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationFoundationError, require_hash
from impodo.domain.serialization import (
    CanonicalJsonObjectHasher,
    canonical_json,
    content_hash,
)
from impodo.domain.shared.models import target_record_binding_hash
from impodo.domain.workspace.business_keys import unique_constraint_fields
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationIdentityStatus,
)
from impodo.domain.workspace.portable_identity import (
    portable_components,
    portable_identity,
)
from impodo.domain.workspace.transfer_execution_rows import (
    compile_transfer_row,
    scalar_field_intent,
)

if TYPE_CHECKING:
    from impodo.application.data_version.company_context_matching_source import (
        CompanyContextMatchingInput,
        CompanyContextMatchingInputs,
    )
    from impodo.application.data_version.company_group_draft_contracts import (
        CompanyGroupDraftRequest,
    )
    from impodo.application.data_version.company_group_identity_service import (
        CompanyContextMatchEvidence,
        CompanyGroupIdentityCandidate,
    )
    from impodo.application.data_version.company_group_operation_ownership import (
        CompanyGroupOperationOwnershipCandidate,
        CompanyLogicalOperationOwner,
    )
    from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
    from impodo.domain.odoo.company_source_projection import CompanyProjectionModel
    from impodo.domain.odoo.contracts import MetadataSnapshot
    from impodo.domain.shared.models import FieldMetadata
    from impodo.domain.workspace.contracts import SchemaField
    from impodo.domain.workspace.destination_matching import DestinationMatchPlan


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDirectCreateModelReadEvidence:
    """Narrow value-free model capability derived from the shared matching read."""

    dataset_id: str
    model: str
    membership_field: str
    key_field: str
    scalar_fields: tuple[tuple[str, str, bool], ...]
    destination_unique_constraint_hashes: tuple[str, ...]
    source_schema_hash: str
    destination_semantic_schema_hash: str

    @property
    def content_hash(self) -> str:
        return content_hash(asdict(self))


@dataclass(frozen=True, slots=True)
class CompanyDirectCreatePreparation:
    """Protected group draft plan digest, not an execution plan or native grant."""

    source_context_hash: str
    destination_context_hash: str
    dataset_id: str
    expected_company_binding_hash: str
    model_evidence_hash: str
    prospective_rows_hash: str
    row_count: int
    contract_version: int = 1

    def __post_init__(self) -> None:
        for value in (
            self.source_context_hash,
            self.destination_context_hash,
            self.expected_company_binding_hash,
            self.model_evidence_hash,
            self.prospective_rows_hash,
        ):
            require_hash(value, "direct_create_preparation_hash")
        if (
            not isinstance(self.dataset_id, str)
            or not self.dataset_id
            or type(self.row_count) is not int
            or self.row_count <= 0
            or type(self.contract_version) is not int
            or self.contract_version != 1
        ):
            raise MigrationFoundationError("Direct company create preparation is invalid")


def _plain_native(field: FieldMetadata | SchemaField | None) -> bool:
    return bool(
        field is not None
        and field.stored is True
        and field.readonly is False
        and field.company_dependent is False
        and field.related is not True
        and field.computed is not True
    )


def qualify_direct_create_models(
    source: CompanyContextMatchingInput,
    models: Sequence[CompanyProjectionModel],
    plan: DestinationMatchPlan,
    metadata: MetadataSnapshot,
    semantic_schema_hash: str,
) -> tuple[CompanyDirectCreateModelReadEvidence, ...]:
    """Qualify strictly bounded direct CREATE shape from the already-read metadata."""
    if (
        not metadata.complete
        or "Odoo unique-constraint access unavailable" in metadata.limitations
        or plan.identity_alias_bindings
    ):
        return ()
    schemas = {model.name: {field.name: field for field in model.fields} for model in source.schema.models}
    manifests = {model.manifest.dataset_id: model.manifest for model in models}
    result = []
    for match in plan.model_matches:
        if (
            not match.destination_create_key_count
            or match.destination_handling != "transfer"
            or match.model == "res.company"
            or not match.ready
            or match.scope_fields
            or len(match.key_fields) != 1
            or match.requires_workflow_handler
            or match.omitted_source_row_numbers
            or match.row_inclusion.mode.value != "all_rows"
        ):
            continue
        manifest = manifests[match.dataset_id]
        member = manifest.membership_field
        if (
            member is None
            or len(manifest.relationship_rules) != 1
            or manifest.relationship_rules[0][:3] != (member, "many2one", "res.company")
            or any(scope != OdooCompanyValueScope.SHARED.value for _, _, scope in manifest.scalar_rules)
            or any(link.dataset_id == match.dataset_id for link in plan.relationship_matches)
        ):
            continue
        model = metadata.models.get(match.model)
        if model is None:
            continue
        source_fields = schemas[match.model]
        destination_fields = model.fields
        source_member = source_fields.get(member)
        destination_member = destination_fields.get(member)
        if (
            not _plain_native(source_member)
            or not _plain_native(destination_member)
            or source_member is None
            or destination_member is None
            or source_member.type != "many2one"
            or destination_member.type != "many2one"
            or source_member.relation != "res.company"
            or destination_member.relation != "res.company"
            or destination_member.searchable is not True
        ):
            continue
        key = match.key_fields[0]
        source_key = source_fields.get(key)
        destination_key = destination_fields.get(key)
        if (
            not _plain_native(source_key)
            or not _plain_native(destination_key)
            or source_key is None
            or destination_key is None
            or source_key.type not in {"char", "text", "selection"}
            or destination_key.type != source_key.type
            or source_key.searchable is not True
            or destination_key.searchable is not True
        ):
            continue
        # A context-filtered absent key alone does not prove a hidden record
        # cannot exist. Retain a real native UNIQUE(key, company) constraint.
        constraints = tuple(sorted(
            content_hash(asdict(item))
            for item in model.unique_constraints
            if set(unique_constraint_fields(item.definition)) == {key, member}
        ))
        if not constraints:
            continue
        scalars = []
        for name, kind, _ in manifest.scalar_rules:
            before, after = source_fields.get(name), destination_fields.get(name)
            if (
                not _plain_native(before)
                or not _plain_native(after)
                or before is None
                or after is None
                or before.type != kind
                or after.type != kind
                or kind in {"binary", "one2many", "many2one", "many2many"}
            ):
                break
            scalars.append((name, kind, after.required))
        else:
            selected = {name for name, _, _ in scalars}
            required = {
                field.name for field in destination_fields.values()
                if field.required and not field.readonly
            }
            if (
                key not in selected
                or selected - set(match.compatible_fields)
                or required - (selected | {member})
                or set(match.unresolved_create_fields) - {member}
                or match.write_blocking_reasons and set(match.write_blocking_reasons) != {"DESTINATION_CREATE_FIELDS_UNRESOLVED"}
                or any(decision.dataset_id == match.dataset_id and (
                    decision.field_name != member
                    or decision.field_type != "many2one"
                    or decision.related_model != "res.company"
                ) for decision in plan.create_field_decisions)
            ):
                continue
            result.append(CompanyDirectCreateModelReadEvidence(
                match.dataset_id, match.model, member, key,
                tuple(sorted(scalars)), tuple(sorted(set(constraints))),
                source.schema.content_hash, semantic_schema_hash,
            ))
    return tuple(result)


def require_direct_create_read_evidence(
    inputs: CompanyContextMatchingInputs, matches: Sequence[CompanyContextMatchEvidence],
) -> None:
    """Re-derive candidate model facts from the exact known matching metadata."""
    for match in matches:
        if not match.direct_create_models and match.direct_create_metadata is None:
            continue
        metadata = match.direct_create_metadata
        hashes = match.semantic_snapshot_hashes
        if metadata is None or hashes is None:
            raise MigrationFoundationError("Direct company create metadata is unavailable")
        payload = metadata_snapshot_payload(metadata)
        if content_hash(payload) != match.plan.destination_schema_snapshot_hash:
            raise MigrationFoundationError("Direct company create metadata binding changed")
        del payload["fingerprint"]["snapshot_timestamp"]
        if (
            content_hash(payload) != hashes[0]
            or qualify_direct_create_models(
                inputs.context_for(match.source_context_hash), inputs.projection.models,
                match.plan, metadata, hashes[0],
            ) != match.direct_create_models
        ):
            raise MigrationFoundationError("Direct company create capability evidence changed")


def _create_values(
    owner: CompanyLogicalOperationOwner, capability: CompanyDirectCreateModelReadEvidence,
) -> dict[str, object] | None:
    result = {}
    for effect_decision in owner.effects:
        effect = effect_decision.comparison.effect
        if (
            effect.value_scope is not OdooCompanyValueScope.SHARED
            or effect.source_context_hashes != owner.source_context_hashes
            or effect.field_name in result
        ):
            return None
        result[effect.field_name] = effect.proposed_value
    if set(result) != {name for name, _, _ in capability.scalar_fields}:
        return None
    for field, _, required in capability.scalar_fields:
        if required and (result[field] is None or isinstance(result[field], str) and not result[field]):
            return None
    return result


def build_direct_create_preparation(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    matches: Sequence[CompanyContextMatchEvidence],
    identity_candidate: CompanyGroupIdentityCandidate,
    ownership: CompanyGroupOperationOwnershipCandidate,
    request: CompanyGroupDraftRequest,
    *,
    cancellation: CancellationProbe | None = None,
) -> tuple[CompanyDirectCreatePreparation, ...]:
    """Hash exact prospective shared compiler rows for each qualified child.

    No child root is allocated. Native CREATE remains explicitly unavailable,
    even for a prepared candidate, until model/transport qualification exists.
    """
    if request.source_archive_coordinator is not None or not request.totals.logical_creates:
        return ()
    owners = {
        dataset_id: {owner.origin.record_id: owner for owner in rows
            if owner.status is CompanyLogicalReviewStatus.CREATE_CANDIDATE}
        for dataset_id, rows in ownership.models
    }
    # Membership is separately captured and reconciled against the original
    # broad and singleton observations. The shared matcher deliberately
    # excludes it from ordinary relationship-origin columns.
    comparisons = dict(identity_candidate.review_models)
    # Any extra relation obligations or context/owner blocker remains outside
    # this direct membership-only create subset.
    unqualified: set[str | None] = {item.owner_key for item in ownership.obligations}
    unqualified.update(
        blocker.owner_key for blocker in ownership.blockers
        if blocker.issue.value != "DEPENDENCY_COMPILATION_REQUIRED"
    )
    if None in unqualified:
        return ()
    result = []
    revision = (request.expected_revision or 0) + 1
    for match in matches:
        require_not_cancelled(cancellation)
        context = match.source_context_hash
        mapped = mapping.context_for(context)
        source = inputs.context_for(context)
        company = mapped.destination_company.company_id
        binding_hash = target_record_binding_hash("res.company", company)
        model_matches = {item.dataset_id: item for item in match.plan.model_matches}
        identity_rows = {item.dataset_id: item.rows for item in match.evidence.models}
        workspace_id = company_child_owner_id(request.owner.group_id, revision, context, workspace=True)
        for capability in match.direct_create_models:
            require_not_cancelled(cancellation)
            dataset = capability.dataset_id
            if not owners.get(dataset):
                continue
            if (
                capability.source_schema_hash != source.schema.content_hash
                or match.semantic_snapshot_hashes is None
                or capability.destination_semantic_schema_hash != match.semantic_snapshot_hashes[0]
            ):
                raise MigrationFoundationError("Direct company create metadata evidence changed")
            hasher = CanonicalJsonObjectHasher()
            hasher.start_array("rows")
            prepared = 0
            for batch in source.source_origins[dataset]:
                for offset, identifier in enumerate(batch.odoo_ids):
                    require_not_cancelled(cancellation)
                    owner = owners[dataset].get(identifier)
                    if (
                        owner is None
                        or owner.owner_key in unqualified
                        or owner.source_context_hashes != (context,)
                        or owner.create_membership_ids != (company,)
                        or owner.origin.write_date != batch.write_dates[offset]
                    ):
                        continue
                    comparison = comparisons[dataset][owner.origin.row_ordinal - 1]
                    member = comparison.membership
                    if (
                        comparison.identity.origin != owner.origin
                        or member.origin != owner.origin
                        or member.mapping_hash != mapping.content_hash
                        or member.field_name != capability.membership_field
                        or member.kind is not CompanyMembershipKind.MANY2ONE
                        or member.observed_source_company_ids != (mapped.source.company_id,)
                        or member.requested_destination_company_ids != (company,)
                        or member.unmapped_source_company_ids
                        or member.issues
                        or len(member.mapped_memberships) != 1
                        or member.mapped_memberships[0].source_context_hash != context
                        or member.mapped_memberships[0].destination_context_hash != mapped.destination_context_hash
                    ):
                        continue
                    source_row = batch.first_row_ordinal + offset
                    identity = identity_rows[dataset][source_row - 1]
                    values = _create_values(owner, capability)
                    if values is None:
                        continue
                    key = values[capability.key_field]
                    token = portable_identity((key,))
                    if (
                        type(key) is not str
                        or key != token
                        or not token
                        or identity.status is not DestinationIdentityStatus.TARGET_MISSING
                        or identity.target_id is not None
                        or identity.source_row_number != source_row
                        or identity.source_token != token
                    ):
                        continue
                    components = portable_components((key,))
                    # The membership is an opaque mapped-company provider,
                    # never a raw source ID. Future execution must independently
                    # re-admit the protected provider and exact native field.
                    value_hash = content_hash({
                        "kind": "DIRECT_COMPANY_CREATE_MEMBERSHIP",
                        "mapping_hash": mapping.content_hash,
                        "destination_context_hash": mapped.destination_context_hash,
                        "company_binding_hash": binding_hash,
                    })
                    row = compile_transfer_row(
                        workspace_id=workspace_id, dataset_id=dataset,
                        dataset_name=model_matches[dataset].dataset_name,
                        source_row=source_row, model=capability.model,
                        identity_token=token, source_identity=components,
                        business_identity=components, business_scope=(),
                        disposition="CREATE", target_id=None,
                        intents=(
                            *(scalar_field_intent(name, value) for name, value in sorted(values.items())),
                            FieldIntent(
                                field=capability.membership_field, kind="relation",
                                action="SET_PROTECTED", protected_value_hash=value_hash,
                                relation_operation="replace", related_model="res.company",
                                related_identity_fields=("name",), dependency_strength="hard",
                            ),
                        ),
                    )
                    hasher.add_encoded_array_item(canonical_json({
                        "owner_key": owner.owner_key,
                        "decision_hash": owner.decision_hash,
                        "row": row.portable_dict(),
                    }))
                    prepared += 1
            hasher.end_array()
            digest = hasher.finish()
            if prepared:
                result.append(CompanyDirectCreatePreparation(
                    context, mapped.destination_context_hash, dataset,
                    binding_hash, capability.content_hash, digest, prepared,
                ))
    return tuple(result)


def prepared_direct_create_count(
    header: Mapping[str, object], *, logical_creates: int,
) -> int:
    """Read the authenticated value-free preparation summary without Odoo I/O."""
    raw = header.get("direct_create_preparation")
    if raw is None:
        return 0
    if not isinstance(raw, list) or not raw:
        raise MigrationFoundationError("Direct company create preparation coverage changed")
    try:
        items = tuple(CompanyDirectCreatePreparation(**item) for item in raw)
    except (TypeError, ValueError) as error:
        raise MigrationFoundationError("Direct company create preparation is invalid") from error
    try:
        mapping_pairs, context_plans = header["mapping_pairs"], header["contexts"]
        if not isinstance(mapping_pairs, list) or not isinstance(context_plans, list):
            raise TypeError("group context")
        mapped = {
            odoo_company_context_hash(pair["source_company_id"], (pair["source_company_id"],)): (
                odoo_company_context_hash(pair["destination_company_id"], (pair["destination_company_id"],)),
                target_record_binding_hash("res.company", pair["destination_company_id"]),
            )
            for pair in mapping_pairs
        }
        create_counts = {
            (context["source_context_hash"], model["dataset_id"]):
                model["destination_create_key_count"]
            for context in context_plans for model in context["plan"]["model_matches"]
        }
    except (KeyError, TypeError, ValueError) as error:
        raise MigrationFoundationError("Direct company create group context changed") from error
    count = sum(item.row_count for item in items)
    if (
        count > logical_creates
        or any(
            mapped.get(item.source_context_hash) != (
                item.destination_context_hash, item.expected_company_binding_hash,
            )
            or item.row_count > create_counts.get((item.source_context_hash, item.dataset_id), 0)
            for item in items
        )
        or len({(item.source_context_hash, item.dataset_id) for item in items}) != len(items)
        or canonical_json([asdict(item) for item in items]) != canonical_json(raw)
    ):
        raise MigrationFoundationError("Direct company create preparation coverage changed")
    return count
