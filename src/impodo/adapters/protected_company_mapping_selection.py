"""Encrypt one exact collectively reviewed company mapping using Project evidence."""

from __future__ import annotations

import json
from dataclasses import asdict
from uuid import uuid4

from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftArtifactReference,
)
from impodo.application.data_version.company_mapping_selection_contracts import (
    CompanyMappingSelectionReceipt,
    CompanyMappingSelectionRequest,
)
from impodo.domain.odoo.company_mapping import (
    OdooCompanyMappingPair,
    OdooReviewedCompanyMapping,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_transfer import OdooVerifiedCompanyChoice
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_database_binding import OdooDatabaseBinding
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import canonical_json, content_hash

from .protected_project_evidence_store import (
    MAX_PROJECT_EVIDENCE_BYTES,
    ProtectedProjectEvidenceStore,
)

_KIND = "odoo-company-mapping-selections"


def _payload(request: CompanyMappingSelectionRequest, mapping: CompanyProjectionMapping) -> dict[str, object]:
    if (
        mapping.content_hash != request.mapping_hash
        or mapping.acceptance_request_hash != request.acceptance.request_hash
        or mapping.source_package_hash != request.acceptance.package_hash
        or mapping.source_scope_hash != request.acceptance.scope_hash
        or mapping.destination_binding.organization_id != request.destination_organization_id
        or (
            request.archive_coordinator is not None
            and mapping.source_scope.choice.database_scope_hash != request.archive_historical_database_scope_hash
        )
        or len(mapping.contexts) != request.company_count
    ):
        raise MigrationFoundationError("The company mapping selection changed")
    return {
        "contract_version": 1,
        "request_hash": request.request_hash,
        "destination_choice": asdict(mapping.destination_choice),
        "pairs": [asdict(pair) for pair in mapping.reviewed_mapping.pairs],
    }


class ProtectedCompanyMappingSelectionStore:
    """No credentials or private company IDs enter the registry/control plane."""

    def __init__(self, evidence: ProtectedProjectEvidenceStore) -> None:
        self._evidence = evidence

    def stage(self, request: CompanyMappingSelectionRequest, mapping: CompanyProjectionMapping) -> CompanyGroupDraftArtifactReference:
        payload = _payload(request, mapping)
        raw = canonical_json(payload).encode("utf-8")
        policy = odoo_source_policy(request.authority.odoo_major)
        project_id = request.owner.project_id
        if policy is None or len(raw) > MAX_PROJECT_EVIDENCE_BYTES or len(raw) + 64 > min(
            policy.max_temporary_bytes,
            policy.max_project_history_bytes - self._evidence.inventory_bytes(project_id, artifact_kind=_KIND),
        ):
            raise MigrationFoundationError("Protected company mapping exceeds its storage budget")
        artifact_id = str(uuid4())
        logical_hash = content_hash(payload)
        stored = self._evidence.put_artifact(
            project_id, artifact_kind=_KIND, artifact_id=artifact_id,
            logical_hash=logical_hash, payload=raw,
        )
        return CompanyGroupDraftArtifactReference(artifact_id, logical_hash, stored.artifact_hash, stored.size_bytes)

    def read(self, receipt: CompanyMappingSelectionReceipt, source_scope: OdooSourceCompanyScope, binding: OdooDatabaseBinding) -> CompanyProjectionMapping:
        request = receipt.request
        reference = receipt.artifact
        key = self._evidence.artifact_storage_key(
            request.owner.project_id, artifact_kind=_KIND,
            artifact_id=reference.artifact_id, logical_hash=reference.logical_hash,
        )
        raw = self._evidence.read(
            request.owner.project_id, storage_key=key,
            logical_hash=reference.logical_hash, expected_artifact_hash=reference.artifact_hash,
        )
        try:
            value = json.loads(raw)
            if content_hash(value) != reference.logical_hash or value["request_hash"] != request.request_hash:
                raise ValueError("binding")
            choice = OdooVerifiedCompanyChoice.from_protected_payload(value["destination_choice"])
            pairs = tuple(OdooCompanyMappingPair(**item) for item in value["pairs"])
            reviewed = OdooReviewedCompanyMapping(source_scope, binding, choice, pairs)
            mapping = CompanyProjectionMapping(
                source_scope, request.acceptance.package_hash, request.acceptance.request_hash,
                reviewed, binding, choice, source_scope_hash=request.acceptance.scope_hash,
            )
            if canonical_json(_payload(request, mapping)).encode("utf-8") != raw:
                raise ValueError("shape")
            return mapping
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise MigrationFoundationError("Stored protected company mapping changed") from error

    def discard_unpublished(self, request: CompanyMappingSelectionRequest, reference: CompanyGroupDraftArtifactReference) -> None:
        self._evidence.discard_unpublished_artifact(
            request.owner.project_id, artifact_kind=_KIND,
            artifact_id=reference.artifact_id, logical_hash=reference.logical_hash,
            expected_artifact_hash=reference.artifact_hash,
        )
