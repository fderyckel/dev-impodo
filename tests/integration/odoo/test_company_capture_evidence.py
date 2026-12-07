"""Authenticate retained company observations and snapshots without Odoo or DuckDB I/O."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import Mock

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_MANIFEST_KEY,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.shared.access import LOCAL_ACTOR
from tests.integration.odoo import test_company_scoped_capture as fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyCaptureEvidenceTests(unittest.TestCase):
    def publish(self, *, selection=None, **kwargs):
        fake, scopes, captures, binding, repository, draft = (
            fixtures.CompanyScopedCaptureTests.fixture(self, **kwargs)
        )
        gateway = fake.gateway()
        plan = captures.prepare(
            binding,
            gateway,
            selection=selection or fixtures.ACCOUNT_SELECTION,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        publisher = CompanyCapturePublicationService(
            scopes, captures, self.test_artifacts, self.test_observations
        )
        publisher.publish(binding, gateway, (plan,), actor=LOCAL_ACTOR)
        package = repository.get_source_package(draft.data_version_id)
        self.assertIsNotNone(package)
        scope = scopes.protected.read(
            package.project_id, package.data_version_id, package.odoo_company_scope
        )
        (dataset,) = package.datasets
        manifest = OdooCompanyCaptureManifest.from_dict(
            dataset.manifest[COMPANY_CAPTURE_MANIFEST_KEY]
        )
        self.assertEqual(manifest.reconstruct_plan(dataset.source), plan)
        return fake, package, scope, manifest

    def test_reopen_complete_model_both_majors_and_modes_without_database_or_remote_reads(
        self,
    ):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fake, package, scope, _ = self.publish(version=version, mode=mode)
                calls = tuple(fake.calls)
                verifier = CompanyCaptureEvidenceVerifier(
                    self.test_artifacts, self.test_observations
                )
                with (
                    count_duckdb_statements() as sql,
                    collect_duckdb_request_timings() as timings,
                ):
                    verifier.verify(package, scope)
                self.assertEqual(timings.connection_count, 0)
                self.assertEqual(timings.schema_check_count, 0)
                self.assertEqual(len(sql), 0)
                self.assertEqual(tuple(fake.calls), calls)

    def test_all_scoped_model_digests_only_retained_broad_facts_and_exact_singletons(
        self,
    ):
        def custom(version, mode):
            fake = fixtures._global_fixture(version, mode)
            fake.rows[(3, 7, 9)][0]["contextual_value"] = "Technical broad anchor only"
            return fake

        selection = OdooCompanyCaptureSelection(
            "x_custom.measure", ("contextual_value",)
        )
        for ids in ((3, 7, 9), (3,)):
            with self.subTest(ids=ids):
                _, package, scope, manifest = self.publish(
                    ids=ids, fake_factory=custom, selection=selection
                )
                self.assertTrue(manifest.internal_anchor)
                observations = tuple(self.test_observations.read(manifest))
                self.assertEqual(dict(observations[0].values), {})
                self.assertEqual(
                    dict(observations[1].values), {"contextual_value": "North"}
                )
                CompanyCaptureEvidenceVerifier(
                    self.test_artifacts, self.test_observations
                ).verify(package, scope)

    def test_tampered_shared_or_encrypted_artifact_is_rejected(self):
        _, package, scope, manifest = self.publish()
        (dataset,) = package.datasets
        verifier = CompanyCaptureEvidenceVerifier(
            self.test_artifacts, self.test_observations
        )
        with self.test_artifacts.materialize_source_snapshot(
            package.data_version_id,
            dataset.snapshot_storage_key,
            expected_sha256=manifest.snapshot_artifact_hash,
        ) as path:
            original = path.read_bytes()
        path.write_bytes(b"not the verified parquet")
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable or changed"):
            verifier.verify(package, scope)
        path.write_bytes(original)
        verifier.verify(package, scope)
        protected_page = next(
            self.test_evidence_root.rglob("odoo-company-observations/*.ipe")
        )
        protected_page.write_bytes(b"not the authenticated page")
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable or changed"):
            verifier.verify(package, scope)

    def test_reopened_model_plan_preserves_explicit_rules_and_multiple_protected_pages(
        self,
    ):
        def custom(version, mode):
            fake = fixtures._global_fixture(version, mode)
            fake.fields["contextual_value"] = fixtures._field("char", store=True)
            fake.fields["reference_company"] = fixtures._field(
                "many2one", relation="res.company"
            )
            fake.rows = {
                context: [
                    fixtures._row(
                        1000 + index,
                        name=f"Shared {index}",
                        contextual_value=False if context == (7,) else "Scoped",
                        reference_company=[7, "Reference only"],
                    )
                    for index in range(501)
                    if context != (7,) or index % 2 == 0
                ]
                for context in fake.rows
            }
            return fake

        selection = OdooCompanyCaptureSelection(
            "x_custom.measure",
            ("name", "contextual_value"),
            ("reference_company",),
            company_scoped_fields=("contextual_value",),
            no_direct_membership=True,
        )
        _, package, scope, manifest = self.publish(
            fake_factory=custom, selection=selection
        )
        self.assertEqual(manifest.reviewed_selection, selection)
        self.assertEqual(manifest.context_row_counts, (501, 501, 251, 501))
        self.assertGreater(len(manifest.pages), 1)
        verifier = CompanyCaptureEvidenceVerifier(
            self.test_artifacts, self.test_observations
        )
        verifier.verify(package, scope)
        (dataset,) = package.datasets
        altered = replace(manifest, context_high_water_hash="sha256:" + "a" * 64)
        altered_dataset = replace(
            dataset,
            manifest={
                **dataset.manifest,
                COMPANY_CAPTURE_MANIFEST_KEY: altered.to_dict(),
            },
        )
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable or changed"):
            verifier.verify(replace(package, datasets=(altered_dataset,)), scope)

    def test_changed_typed_values_visibility_proof_and_retired_draft_are_rejected(self):
        _, package, scope, manifest = self.publish()
        facts = tuple(self.test_observations.read(manifest))
        verifier = CompanyCaptureEvidenceVerifier(self.test_artifacts, Mock())
        reader = Mock()
        reader.read_schema.return_value = self.test_observations.read_schema(manifest)
        for candidate in (
            facts[:-1],
            (*facts[:1], replace(facts[1], values=(("code", "Changed"),)), *facts[2:]),
            (*facts[:1], replace(facts[1], company_id=999), *facts[2:]),
            (*facts[:1], replace(facts[1], record_id=999), *facts[2:]),
        ):
            reader.read.side_effect = lambda _, candidate=candidate: iter(candidate)
            with self.assertRaises(MigrationFoundationError):
                CompanyCaptureEvidenceVerifier(self.test_artifacts, reader).verify(
                    package, scope
                )
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable"):
            verifier.verify(
                package, replace(scope, generation_hash="sha256:" + "a" * 64)
            )
        (dataset,) = package.datasets
        with self.assertRaisesRegex(
            MigrationFoundationError, "source proof|reviewed plan"
        ):
            manifest.reconstruct_plan(
                replace(dataset.source, read_permission_hash="sha256:" + "b" * 64)
            )
        with self.assertRaisesRegex(
            MigrationFoundationError,
            "retired contract.*fresh Data version.*capture again",
        ):
            OdooCompanyCaptureManifest.from_dict(
                {**manifest.to_dict(), "contract_version": 1}
            )
        with self.assertRaises(OdooSourceCaptureCancelled):
            verifier.verify(package, scope, cancellation=lambda: True)

    def test_retained_metadata_is_authentic_and_matches_exact_qualified_plan(self):
        for version in ("19.0", "20.0"):
            with self.subTest(version=version):
                fake, package, scope, manifest = self.publish(version=version)
                calls = tuple(fake.calls)
                schema = self.test_observations.read_schema(manifest)
                self.assertEqual(schema.odoo_major, int(version.split(".")[0]))
                self.assertEqual(schema.model, manifest.model)
                self.assertIn("code", {item.name for item in schema.fields})
                reader = Mock(wraps=self.test_observations)
                # A coherent schema with changed field shape is still not the
                # exact reviewed source metadata. Reject before row callbacks.
                changed = replace(
                    schema,
                    fields=tuple(
                        replace(item, label="Different fictional label")
                        if item.name == "code"
                        else item
                        for item in schema.fields
                    ),
                )
                reader.read_schema.return_value = changed
                verifier = CompanyCaptureEvidenceVerifier(self.test_artifacts, reader)
                with self.assertRaisesRegex(
                    MigrationFoundationError, "unavailable or changed"
                ) as rejected:
                    verifier.verify(package, scope)
                self.assertIn(
                    "model metadata changed", str(rejected.exception.__cause__)
                )
                reader.read.assert_not_called()
                self.assertEqual(tuple(fake.calls), calls)


if __name__ == "__main__":
    unittest.main()
