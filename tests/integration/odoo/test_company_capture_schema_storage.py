"""Protect captured company-model metadata and account for its exact bytes."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from itertools import product
from uuid import uuid4

from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_MANIFEST_KEY,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import LOCAL_ACTOR
from tests.integration.odoo import test_company_scoped_capture as fixtures

_LABEL = "Fictional protected model field label"


def _custom(version, mode):
    fake = fixtures._global_fixture(version, mode)
    fake.fields["name"]["string"] = _LABEL
    return fake


class CompanyCaptureSchemaStorageTests(unittest.TestCase):
    def _publish(self, *, version="20.0", mode="REMOTE"):
        fake, scopes, captures, binding, repository, draft = (
            fixtures.CompanyScopedCaptureTests.fixture(
                self, version=version, mode=mode, fake_factory=_custom
            )
        )
        gateway = fake.gateway()
        plan = captures.prepare(
            binding,
            gateway,
            selection=OdooCompanyCaptureSelection(fake.model, ("contextual_value",)),
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        publisher = CompanyCapturePublicationService(
            scopes, captures, self.test_artifacts, self.test_observations
        )
        published = publisher.publish(binding, gateway, (plan,), actor=LOCAL_ACTOR)
        self.assertEqual(
            repository.get_source_package(draft.data_version_id), published
        )
        (dataset,) = published.datasets
        manifest = OdooCompanyCaptureManifest.from_dict(
            dataset.manifest[COMPANY_CAPTURE_MANIFEST_KEY]
        )
        self.assertEqual(manifest.reconstruct_plan(dataset.source), plan)
        schema = self.test_observations.read_schema(manifest)
        return dataset, manifest, schema

    def test_reviewed_metadata_is_retained_protected_for_both_majors_and_modes(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                dataset, manifest, schema = self._publish(version=version, mode=mode)
                self.assertEqual(schema.model, manifest.model)
                self.assertEqual(schema.odoo_major, int(version.split(".")[0]))
                fields = {
                    field.name: field for field in schema.to_schema_model().fields
                }
                self.assertEqual(fields["name"].label, _LABEL)
                self.assertFalse(fields["contextual_value"].stored)
                self.assertEqual(fields["factor"].type, "float")
                self.assertNotIn(_LABEL, json.dumps(dataset.manifest))
                self.assertEqual(
                    set(manifest.to_dict()["schema"]),
                    {"logical_hash", "artifact_hash", "size_bytes"},
                )
                self.assertEqual(
                    self.test_observations.inventory_bytes(manifest.project_id),
                    manifest.protected_size_bytes,
                )
                (schema_artifact,) = self.test_evidence_root.rglob(
                    "odoo-company-capture-schemas/*.ipe"
                )
                self.assertEqual(
                    schema_artifact.stat().st_size, manifest.schema.size_bytes
                )
                self.assertNotIn(_LABEL.encode(), schema_artifact.read_bytes())

    def test_metadata_reference_is_generation_bound_and_budgeted(self):
        _, manifest, schema = self._publish()
        store = self.test_observations
        original_bytes = store.inventory_bytes(manifest.project_id)
        publication = str(uuid4())
        arguments = (
            manifest.project_id,
            publication,
            manifest.plan_hash,
            manifest.snapshot_hash,
            schema,
        )
        with self.assertRaisesRegex(MigrationFoundationError, "byte limit"):
            store.put_schema(*arguments, maximum_bytes=manifest.schema.size_bytes - 1)
        self.assertEqual(store.inventory_bytes(manifest.project_id), original_bytes)
        reference = store.put_schema(
            *arguments, maximum_bytes=manifest.schema.size_bytes
        )
        self.assertEqual(reference.size_bytes, manifest.schema.size_bytes)
        self.assertEqual(reference.logical_hash, manifest.schema.logical_hash)
        new_manifest = replace(manifest, publication_id=publication, schema=reference)
        self.assertEqual(store.read_schema(new_manifest), schema)
        self.assertEqual(
            store.inventory_bytes(manifest.project_id),
            original_bytes + reference.size_bytes,
        )
        for changed in (
            replace(manifest, snapshot_hash=content_hash("different snapshot")),
            replace(manifest, schema=reference),
            replace(
                manifest,
                schema=replace(
                    manifest.schema, size_bytes=manifest.schema.size_bytes + 1
                ),
            ),
        ):
            with self.assertRaisesRegex(
                MigrationFoundationError, "unavailable or changed"
            ):
                store.read_schema(changed)
        store.discard_schema(
            manifest.project_id, publication, manifest.plan_hash, reference
        )
        self.assertEqual(store.inventory_bytes(manifest.project_id), original_bytes)
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable or changed"):
            store.read_schema(new_manifest)
        self.assertEqual(store.read_schema(manifest), schema)
        (artifact,) = self.test_evidence_root.rglob(
            "odoo-company-capture-schemas/*.ipe"
        )
        artifact.write_bytes(b"changed metadata")
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable or changed"):
            store.read_schema(manifest)

    def test_previous_manifest_contract_requires_fresh_capture(self):
        _, manifest, _ = self._publish()
        previous = dict(manifest.to_dict(), contract_version=2)
        previous.pop("schema")
        with self.assertRaisesRegex(
            MigrationFoundationError,
            "retired contract.*fresh Data version.*capture again",
        ):
            OdooCompanyCaptureManifest.from_dict(previous)
