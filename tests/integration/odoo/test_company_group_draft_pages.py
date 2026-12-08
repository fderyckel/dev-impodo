"""Bound protected draft pagination and authenticate each exact historical page."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from uuid import uuid4

from impodo.adapters.protected_company_group_draft import (
    ProtectedCompanyGroupDraftStore,
)
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.adapters.protected_project_evidence_store import (
    ProtectedProjectEvidenceStore,
)
from impodo.application.data_version.company_acceptance_receipt import (
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftAuthority,
    CompanyGroupDraftOwner,
    CompanyGroupDraftRequest,
    CompanyGroupDraftRevision,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewTotals,
)
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import (
    CanonicalJsonObjectHasher,
    canonical_json,
    content_hash,
)
from impodo.domain.shared.access import LOCAL_ACTOR


class CompanyGroupDraftPageTests(unittest.TestCase):
    def test_page_offsets_coverage_and_failed_stage_are_bounded(self) -> None:
        with TemporaryDirectory() as directory:
            evidence = ProtectedProjectEvidenceStore(directory, MemorySecretStore())
            store = ProtectedCompanyGroupDraftStore(evidence, page_bytes=1024)
            owner = CompanyGroupDraftOwner(*(str(uuid4()) for _ in range(5)))
            digest = content_hash("draft")
            contexts = ((digest, digest),)
            order = {"candidate": "order"}
            counts = (("first", 3), ("empty", 0), ("second", 4))
            rows = []
            hasher = CanonicalJsonObjectHasher()
            hasher.add_value("context_plan_hashes", contexts)
            hasher.add_value("contract_version", 1)
            hasher.add_value("mapping_hash", digest)
            hasher.add_value("order", order)
            hasher.add_value("projection_hash", digest)
            hasher.start_array("rows")
            for dataset_id, count in counts:
                for ordinal in range(1, count + 1):
                    decision_hash = content_hash((dataset_id, ordinal))
                    hasher.add_encoded_array_item(
                        canonical_json((dataset_id, ordinal, decision_hash))
                    )
                    rows.append(
                        {
                            "dataset_id": dataset_id,
                            "row_ordinal": ordinal,
                            "origin": {},
                            "identity": {},
                            "source_membership": {},
                            "impact": {},
                            "comparisons": {"value": "Protected fictional value"},
                            "decision": {"decision_hash": decision_hash},
                        }
                    )
            hasher.end_array()
            review_hash = hasher.finish()
            acceptance = CompanySourceAcceptanceReceipt(
                owner.project_id,
                owner.data_version_id,
                1,
                digest,
                digest,
                digest,
                digest,
                digest,
                owner.source_workspace_id,
                "fictional",
                1,
                str(uuid4()),
            )
            request = CompanyGroupDraftRequest(
                owner,
                str(uuid4()),
                None,
                acceptance,
                digest,
                digest,
                review_hash,
                content_hash(order),
                digest,
                contexts,
                CompanyGroupDraftAuthority(
                    digest,
                    content_hash("destination"),
                    digest,
                    digest,
                    digest,
                    digest,
                    1,
                    20,
                ),
                CompanyGroupReviewTotals(0, 0, 7, 0, 0),
            )
            header = {
                "source_scope_hash": digest,
                "projection_hash": digest,
                "mapping_hash": digest,
                "review_hash": review_hash,
                "order": order,
                "ownership_hash": digest,
                "context_plan_hashes": contexts,
                "model_row_counts": counts,
            }
            staged = store.stage(request, header, rows)
            revision = CompanyGroupDraftRevision(
                request, staged.reference, LOCAL_ACTOR.identity, datetime.now(UTC)
            )
            manifest = store.read_manifest(revision)
            self.assertGreater(len(manifest.pages), 1)
            self.assertEqual(
                tuple(
                    row
                    for number in range(1, len(manifest.pages) + 1)
                    for row in store.read_page(revision, manifest, number)
                ),
                tuple(rows),
            )
            self.assertEqual(
                store.read_page(revision, manifest, len(manifest.pages))[-1], rows[-1]
            )
            with self.assertRaises(MigrationFoundationError):
                store.read_page(revision, manifest, len(manifest.pages) + 1)
            with self.assertRaises(MigrationFoundationError):
                store.read_page(revision, replace(manifest, header={}), 1)
            prior_size = evidence.inventory_bytes(
                owner.project_id, artifact_kind="odoo-company-group-drafts"
            )
            tampered = dict(rows[-1], decision={"decision_hash": digest})
            with self.assertRaisesRegex(MigrationFoundationError, "meaning changed"):
                store.stage(request, header, [*rows[:-1], tampered])
            self.assertEqual(
                evidence.inventory_bytes(
                    owner.project_id, artifact_kind="odoo-company-group-drafts"
                ),
                prior_size,
            )
            self.assertEqual(
                store.read_manifest(revision).request_hash, request.request_hash
            )
