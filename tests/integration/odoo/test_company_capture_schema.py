"""Retain verified full metadata during both supported company capture modes."""

from __future__ import annotations

import unittest
from itertools import product

from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo_source_capture import (
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureConsistencyError,
)
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.shared.models import UniqueConstraintMetadata
from tests.integration.odoo import test_company_scoped_capture as fixtures


class CompanyCaptureSchemaTests(unittest.TestCase):
    def test_capture_retains_actual_full_metadata_and_rejects_drift(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fixture = fixtures.CompanyScopedCaptureTests()
                self.addCleanup(fixture.doCleanups)
                fake, _, service, binding, repository, draft = fixture.fixture(
                    version=version,
                    mode=mode,
                    fake_factory=fixtures._global_fixture,
                )
                fake.constraint_rows = [
                    {
                        "id": 901,
                        "name": "fictional_unique",
                        "definition": "UNIQUE(name)",
                        "model": [31, fake.model],
                    }
                ]
                gateway = fake.gateway()
                selected = OdooCompanyCaptureSelection(
                    fake.model, ("contextual_value",)
                )
                plan = service.prepare(
                    binding,
                    gateway,
                    selection=selected,
                    actor=LOCAL_ACTOR,
                    expected_package_revision=draft.revision,
                )
                result = service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
                schema = result.schema
                self.assertEqual(schema.odoo_major, int(version.split(".")[0]))
                self.assertEqual(schema.model, fake.model)
                self.assertEqual(
                    {field.name for field in schema.fields}, set(fake.fields)
                )
                self.assertEqual(
                    schema.unique_constraints,
                    (UniqueConstraintMetadata("fictional_unique", "UNIQUE(name)"),),
                )
                self.assertEqual(
                    CompanyCaptureModelSchema.from_protected_json(
                        schema.to_protected_json()
                    ),
                    schema,
                )
                # The exact same existing metadata probes now retain declared
                # uniqueness. The shared adapter need not re-read to publish it.
                fields_reads = sum(
                    url.endswith(f"/{fake.model}/fields_get") for url, _ in fake.calls
                )
                constraint_reads = sum(
                    url.endswith("/ir.model.constraint/search_read")
                    for url, _ in fake.calls
                )
                self.assertEqual(fields_reads, constraint_reads)
                self.assertFalse(
                    any(url.endswith("/default_get") for url, _ in fake.calls)
                )
                fake.value_reads.clear()
                # A previously unbound and unselected field now participates in
                # the complete matching schema: no business rows may be read.
                fake.fields["factor"]["string"] = "Changed unselected label"
                with self.assertRaises(OdooSourceCaptureConsistencyError):
                    service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
                self.assertEqual(fake.value_reads, {})
                del fake.fields["factor"]["string"]
                fake.constraint_rows[0]["definition"] = "UNIQUE(contextual_value)"
                with self.assertRaises(OdooSourceCaptureConsistencyError):
                    service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
                self.assertEqual(fake.value_reads, {})
                # Missing access is not equivalent to no declared constraints.
                fake.failure = "constraint_access"
                with self.assertRaisesRegex(
                    OdooSourceCaptureConfigurationError,
                    "constraint metadata is unavailable",
                ):
                    service.prepare(
                        binding,
                        gateway,
                        selection=selected,
                        actor=LOCAL_ACTOR,
                        expected_package_revision=draft.revision,
                    )
                self.assertEqual(fake.value_reads, {})
                self.assertEqual(
                    repository.get_source_package(draft.data_version_id), draft
                )
