"""Encrypt one bounded immutable plan artifact per group-owned child DRAFT."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import asdict
from hashlib import sha256
from uuid import uuid4

from impodo.application.data_version.company_group_child_plan import (
    CompanyGroupCompiledDrafts,
)
from impodo.application.data_version.company_group_compiled_contracts import (
    CompanyCompiledDraftReceipt,
    CompanyCompiledDraftRequest,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftArtifactReference,
)
from impodo.application.shared.secrets import SecretStoreError
from impodo.domain.cutover.models import MigrationCutoverError
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import canonical_json, content_hash

from .protected_project_evidence_store import (
    MAX_PROJECT_EVIDENCE_BYTES,
    ProtectedProjectEvidenceStore,
)

_KIND = "odoo-company-compiled-drafts"


class ProtectedCompanyCompiledDraftStore:
    """Keep scalar values/identities encrypted; registry retains only hashes."""

    def __init__(self, evidence: ProtectedProjectEvidenceStore) -> None:
        self._evidence = evidence

    def stage(
        self,
        request: CompanyCompiledDraftRequest,
        compiled: CompanyGroupCompiledDrafts,
        *,
        odoo_major: int,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyCompiledDraftReceipt:
        if request.child_receipt != compiled.inputs.receipt:
            raise MigrationFoundationError("Company compiled DRAFT changed")
        policy = odoo_source_policy(odoo_major)
        if policy is None:
            raise MigrationFoundationError(
                "Company compiled DRAFT policy is unsupported"
            )
        project_id = request.child_receipt.request.project_id
        budget = min(
            policy.max_temporary_bytes,
            policy.max_project_history_bytes
            - self._evidence.inventory_bytes(project_id, artifact_kind=_KIND),
        )
        references: list[CompanyGroupDraftArtifactReference] = []
        try:
            for plan, child in zip(compiled.plans, request.children, strict=True):
                require_not_cancelled(cancellation)
                raw = canonical_json(plan.to_dict()).encode("utf-8")
                if "sha256:" + sha256(raw).hexdigest() != child.plan_hash:
                    raise MigrationFoundationError("Company compiled DRAFT changed")
                if len(raw) > MAX_PROJECT_EVIDENCE_BYTES or len(raw) + 64 > budget:
                    raise MigrationFoundationError(
                        "Compiled company child exceeds the protected plan or storage limit; reduce scope"
                    )
                artifact_id = str(uuid4())
                stored = self._evidence.put_artifact(
                    project_id,
                    artifact_kind=_KIND,
                    artifact_id=artifact_id,
                    logical_hash=child.plan_hash,
                    payload=raw,
                )
                references.append(
                    CompanyGroupDraftArtifactReference(
                        artifact_id,
                        child.plan_hash,
                        stored.artifact_hash,
                        stored.size_bytes,
                    )
                )
                budget -= stored.size_bytes
            require_not_cancelled(cancellation)
            return CompanyCompiledDraftReceipt(request, tuple(references))
        except BaseException as error:
            try:
                self._discard(project_id, tuple(references))
            except (
                OSError,
                MigrationCutoverError,
                MigrationFoundationError,
                SecretStoreError,
            ):
                error.add_note("Unpublished compiled company DRAFT cleanup failed")
            raise

    def discard_unpublished(self, receipt: CompanyCompiledDraftReceipt) -> None:
        self._discard(
            receipt.request.child_receipt.request.project_id, receipt.artifacts
        )

    def _discard(
        self,
        project_id: str,
        references: tuple[CompanyGroupDraftArtifactReference, ...],
    ) -> None:
        for item in references:
            self._evidence.discard_unpublished_artifact(
                project_id,
                artifact_kind=_KIND,
                artifact_id=item.artifact_id,
                logical_hash=item.logical_hash,
                expected_artifact_hash=item.artifact_hash,
            )

    def read(self, receipt: CompanyCompiledDraftReceipt) -> Iterator[dict[str, object]]:
        """Authenticate one bounded child at a time; no ordinary snapshot decoder."""
        project_id = receipt.request.child_receipt.request.project_id
        for child, reference, manifest in zip(
            receipt.request.child_receipt.children,
            receipt.artifacts,
            receipt.request.children,
            strict=True,
        ):
            key = self._evidence.artifact_storage_key(
                project_id,
                artifact_kind=_KIND,
                artifact_id=reference.artifact_id,
                logical_hash=reference.logical_hash,
            )
            raw = self._evidence.read(
                project_id,
                storage_key=key,
                logical_hash=reference.logical_hash,
                expected_artifact_hash=reference.artifact_hash,
            )
            try:
                value = json.loads(raw)
                version = value.get("contract_version") if isinstance(value, dict) else None
                scoped = bool(
                    isinstance(value, dict)
                    and isinstance(value.get("datasets"), list)
                    and any(item["scope_fields"] for item in value["datasets"])
                )
                if (
                    not isinstance(value, dict)
                    or set(value)
                    != ({
                        "contract_version",
                        "state",
                        "child",
                        "child_receipt_hash",
                        "review_hash",
                        "ownership_hash",
                        "mask_hash",
                        "target_setup_hash",
                        "datasets",
                        "rows",
                        "relationship_plan",
                        "uncompiled",
                    } | ({"scoped_memberships"} if version == 2 else set()))
                    or type(version) is not int
                    or version not in (1, 2)
                    or (version == 2) != scoped
                    or (scoped and (
                        not isinstance(value["scoped_memberships"], list)
                        or not value["scoped_memberships"]
                    ))
                    or value["state"] != "DRAFT"
                    or canonical_json(value["child"]) != canonical_json(asdict(child))
                    or value["child_receipt_hash"]
                    != receipt.request.child_receipt.content_hash
                    or value["review_hash"] != receipt.request.review_hash
                    or value["ownership_hash"] != receipt.request.ownership_hash
                    or value["mask_hash"] != manifest.mask_hash
                    or value["target_setup_hash"] != manifest.target_setup_hash
                    or len(value["rows"]) != manifest.compiled_rows
                    or len(value["uncompiled"]) != manifest.unresolved_rows
                    or content_hash(value) != reference.logical_hash
                    or canonical_json(value).encode("utf-8") != raw
                ):
                    raise ValueError("shape")
            except (TypeError, ValueError, KeyError) as error:
                raise MigrationFoundationError(
                    "Protected compiled company DRAFT changed"
                ) from error
            yield value
