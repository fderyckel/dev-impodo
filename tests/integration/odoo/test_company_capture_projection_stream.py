"""Stream accepted company records through the exact retained-evidence verifier."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import Mock
from uuid import uuid4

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


class CompanyCaptureProjectionStreamTests(unittest.TestCase):
    def _accepted(self, *, selection=None, **kwargs):
        fixture = fixtures.CompanyScopedCaptureTests()
        self.addCleanup(fixture.doCleanups)
        fake, scopes, captures, binding, repository, draft = fixture.fixture(**kwargs)
        gateway = fake.gateway()
        plan = captures.prepare(
            binding,
            gateway,
            selection=selection or fixtures.ACCOUNT_SELECTION,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        publisher = CompanyCapturePublicationService(
            scopes, captures, fixture.test_artifacts, fixture.test_observations
        )
        published = publisher.publish(binding, gateway, (plan,), actor=LOCAL_ACTOR)
        scope = scopes.protected.read(
            published.project_id,
            published.data_version_id,
            published.odoo_company_scope,
        )
        verifier = CompanyCaptureEvidenceVerifier(
            fixture.test_artifacts, fixture.test_observations
        )
        data = repository.get_data_version(published.data_version_id)
        frozen = scopes.accept_capture_set(
            binding,
            verifier,
            actor=LOCAL_ACTOR,
            expected_data_version_revision=data.optimistic_revision,
            expected_package_revision=published.revision,
            operation_id=str(uuid4()),
        )
        manifest = OdooCompanyCaptureManifest.from_dict(
            frozen.datasets[0].manifest[COMPANY_CAPTURE_MANIFEST_KEY]
        )
        return fake, fixture, published, frozen, scope, manifest, verifier

    def test_unique_origins_and_contexts_without_database_or_odoo_calls(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fake, _, _, frozen, scope, manifest, verifier = self._accepted(
                    version=version, mode=mode
                )
                calls = tuple(fake.calls)
                records = []

                def consume(model, ordinal, record, manifest=manifest, records=records):
                    self.assertEqual(model, manifest)
                    self.assertEqual(ordinal, len(records) + 1)
                    records.append(record)

                with (
                    count_duckdb_statements() as sql,
                    collect_duckdb_request_timings() as timings,
                ):
                    verifier.scan_accepted_rows(frozen, scope, consume)
                self.assertEqual(timings.connection_count, 0)
                self.assertEqual(timings.schema_check_count, 0)
                self.assertEqual(len(sql), 0)
                self.assertEqual(tuple(fake.calls), calls)
                self.assertEqual(
                    [row.record_id for row in records], [101, 102, 103, 104]
                )
                shared, north, south, incomplete = records
                self.assertEqual(
                    dict(shared.broad_relationships)["company_ids"], (3, 7)
                )
                self.assertEqual(
                    [
                        (
                            item.company_id,
                            dict(item.values)["code"],
                            dict(item.relationships)["company_ids"],
                        )
                        for item in shared.observations
                    ],
                    [(3, "400000", (3,)), (7, "411000", (7,)), (9, "400000", ())],
                )
                self.assertEqual(
                    dict(north.broad_relationships)["company_ids"], (3, 99)
                )
                self.assertEqual(
                    [item.company_id for item in north.observations], [3, 9]
                )
                self.assertFalse(dict(south.shared_values)["active"])
                self.assertEqual(
                    [item.company_id for item in incomplete.observations], [7]
                )
                self.assertIsNone(dict(incomplete.observations[0].values)["code"])
                self.assertNotIn("400000", repr(shared))
                self.assertNotIn("400000", repr(shared.observations[0]))

    def test_all_scoped_anchor_and_singleton_do_not_create_shared_values(self):
        selection = OdooCompanyCaptureSelection(
            "x_custom.measure", ("contextual_value",)
        )

        def custom(version, mode):
            fake = fixtures._global_fixture(version, mode)
            fake.rows[(3, 7, 9)][0]["contextual_value"] = "Unretained broad value"
            return fake

        for version, ids in product(("19.0", "20.0"), ((3, 7, 9), (9,))):
            with self.subTest(version=version, ids=ids):
                _, _, _, frozen, scope, manifest, verifier = self._accepted(
                    version=version, ids=ids, fake_factory=custom, selection=selection
                )
                self.assertTrue(manifest.internal_anchor)
                records = []
                verifier.scan_accepted_rows(
                    frozen,
                    scope,
                    lambda _, ordinal, record, records=records: records.append(
                        (ordinal, record)
                    ),
                )
                ((ordinal, record),) = records
                self.assertEqual(ordinal, 1)
                self.assertEqual(record.shared_values, ())
                self.assertEqual(record.broad_relationships, ())
                self.assertEqual(
                    [
                        (obs.company_id, dict(obs.values)["contextual_value"])
                        for obs in record.observations
                    ],
                    [(3, "North"), (7, None), (9, "Branch")]
                    if len(ids) == 3
                    else [(9, "Branch")],
                )

    def test_branch_only_membership_is_not_inferred_from_visibility(self):
        _, _, _, frozen, scope, _, verifier = self._accepted(ids=(9,))
        records = []
        verifier.scan_accepted_rows(
            frozen, scope, lambda _model, _ordinal, record: records.append(record)
        )
        self.assertEqual([record.record_id for record in records], [101, 102])
        self.assertEqual(
            [record.broad_relationships for record in records],
            [(("company_ids", ()),)] * 2,
        )
        self.assertEqual(
            [record.observations[0].company_id for record in records], [9, 9]
        )

    def test_multi_page_custom_model_keeps_only_observed_context_values(self):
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
        for version in ("19.0", "20.0"):
            with self.subTest(version=version):
                _, _, _, frozen, scope, manifest, verifier = self._accepted(
                    version=version, fake_factory=custom, selection=selection
                )
                self.assertGreater(len(manifest.pages), 1)
                count = 0

                def consume(model, ordinal, record, manifest=manifest):
                    nonlocal count
                    self.assertEqual(model, manifest)
                    self.assertEqual(ordinal, count + 1)
                    self.assertEqual(record.record_id, 1000 + count)
                    self.assertEqual(
                        dict(record.shared_values), {"name": f"Shared {count}"}
                    )
                    self.assertEqual(
                        dict(record.broad_relationships), {"reference_company": (7,)}
                    )
                    self.assertEqual(
                        [
                            (obs.company_id, dict(obs.values)["contextual_value"])
                            for obs in record.observations
                        ],
                        [(3, "Scoped"), (7, None), (9, "Scoped")]
                        if count % 2 == 0
                        else [(3, "Scoped"), (9, "Scoped")],
                    )
                    count += 1

                verifier.scan_accepted_rows(frozen, scope, consume)
                self.assertEqual(count, 501)

    def test_rejects_unaccepted_or_changed_evidence_before_emitting(self):
        _, fixture, published, frozen, scope, manifest, verifier = self._accepted()
        consume = Mock()
        with self.assertRaisesRegex(
            MigrationFoundationError, "requires an accepted source"
        ):
            verifier.scan_accepted_rows(published, scope, consume)
        with self.assertRaisesRegex(
            MigrationFoundationError, "scope does not match acceptance"
        ):
            verifier.scan_accepted_rows(
                frozen, replace(scope, generation_hash="sha256:" + "a" * 64), consume
            )
        with fixture.test_artifacts.materialize_source_snapshot(
            frozen.data_version_id,
            frozen.datasets[0].snapshot_storage_key,
            expected_sha256=manifest.snapshot_artifact_hash,
        ) as path:
            original = path.read_bytes()
        path.write_bytes(b"changed parquet")
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable or changed"):
            verifier.scan_accepted_rows(frozen, scope, consume)
        path.write_bytes(original)
        protected_page = next(
            fixture.test_evidence_root.rglob("odoo-company-observations/*.ipe")
        )
        protected_page.write_bytes(b"changed protected page")
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable or changed"):
            verifier.scan_accepted_rows(frozen, scope, consume)
        consume.assert_not_called()

    def test_final_context_digest_and_cancellation_never_complete_partial_scan(self):
        _, fixture, _, frozen, scope, manifest, verifier = self._accepted()
        facts = tuple(fixture.test_observations.read(manifest))
        reader = Mock()
        reader.read_schema.return_value = fixture.test_observations.read_schema(
            manifest
        )
        reader.read.return_value = iter(
            (*facts[:-1], replace(facts[-1], values=(("code", "Changed"),)))
        )
        changed = CompanyCaptureEvidenceVerifier(fixture.test_artifacts, reader)
        consume = Mock()
        with self.assertRaisesRegex(
            MigrationFoundationError, "unavailable or changed"
        ) as rejected:
            changed.scan_accepted_rows(frozen, scope, consume)
        self.assertIn("context digests changed", str(rejected.exception.__cause__))
        self.assertEqual(consume.call_count, 4)
        reader.read.assert_called_once_with(manifest)
        consume.reset_mock()
        with self.assertRaises(OdooSourceCaptureCancelled):
            verifier.scan_accepted_rows(
                frozen, scope, consume, cancellation=lambda: consume.call_count >= 1
            )
        self.assertEqual(consume.call_count, 1)

        consume.reset_mock()
        consume.side_effect = ValueError("Projection consumer failed")
        with self.assertRaisesRegex(ValueError, "Projection consumer failed"):
            verifier.scan_accepted_rows(frozen, scope, consume)
        self.assertEqual(consume.call_count, 1)


if __name__ == "__main__":
    unittest.main()
