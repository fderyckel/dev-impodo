"""Keep complete reviewed schema evidence immutable, exact and model-neutral."""

from __future__ import annotations

import json
import unittest
from dataclasses import asdict, replace

from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.odoo.company_scoped_capture import (
    OdooCompanyCaptureSelection,
    qualify_company_schema,
)
from impodo.domain.odoo_source_capture import (
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureConsistencyError,
)
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    UniqueConstraintMetadata,
)
from impodo.domain.workspace.contracts import SchemaField
from tests.domain.odoo import test_company_source_projection as fixtures


def _metadata():
    return ModelMetadata(
        "x_capture.metadata",
        "Fictional reviewed model",
        {
            "write_date": FieldMetadata(
                "write_date",
                "datetime",
                readonly=True,
                stored=True,
                company_dependent=False,
            ),
            "code": FieldMetadata(
                "code",
                "char",
                label="Reviewed code",
                stored=True,
                company_dependent=False,
                exportable=True,
                searchable=True,
            ),
            "status": FieldMetadata(
                "status",
                "selection",
                label="Unselected status",
                selection=(("active", "Active"), ("archived", "Archived")),
                readonly=True,
                stored=True,
                computed=False,
            ),
            "amount": FieldMetadata(
                "amount",
                "monetary",
                currency_field="currency_id",
                digits=(16, 4),
            ),
        },
        (
            UniqueConstraintMetadata("reviewed_code_unique", "UNIQUE(code)"),
            UniqueConstraintMetadata("other_rule", "UNIQUE(status, code)"),
        ),
    )


class CompanyCaptureModelSchemaTests(unittest.TestCase):
    def test_exact_full_schema_round_trip_and_shared_model_for_both_majors(self):
        metadata = _metadata()
        for major in (19, 20):
            with self.subTest(major=major):
                schema = CompanyCaptureModelSchema.from_model_metadata(major, metadata)
                serialized = schema.to_protected_json()
                self.assertEqual(
                    CompanyCaptureModelSchema.from_protected_json(serialized), schema
                )
                reversed_metadata = replace(
                    metadata,
                    fields=dict(reversed(tuple(metadata.fields.items()))),
                    unique_constraints=tuple(reversed(metadata.unique_constraints)),
                )
                reversed_schema = CompanyCaptureModelSchema.from_model_metadata(
                    major, reversed_metadata
                )
                self.assertEqual(reversed_schema.content_hash, schema.content_hash)
                self.assertEqual(reversed_schema.to_protected_json(), serialized)
                shared = schema.to_schema_model()
                self.assertEqual(shared.name, metadata.model)
                self.assertEqual(shared.label, metadata.description)
                self.assertEqual(
                    shared.fields,
                    tuple(SchemaField(**asdict(field)) for field in schema.fields),
                )
                self.assertEqual(shared.unique_constraints, schema.unique_constraints)
                self.assertNotIn("Unselected status", repr(schema))
                self.assertFalse(
                    any(field.create_default_present for field in shared.fields)
                )

    def test_every_reviewed_metadata_change_invalidates_qualified_plan(self):
        for major in (19, 20):
            scope = fixtures._scope(major)
            selection = OdooCompanyCaptureSelection("x_capture.metadata", ("code",))
            metadata = _metadata()
            schema = CompanyCaptureModelSchema.from_model_metadata(major, metadata)
            spec = qualify_company_schema(scope, selection, schema)
            for changed in (
                replace(
                    metadata,
                    fields={
                        **metadata.fields,
                        "status": replace(
                            metadata.fields["status"], label="Changed label"
                        ),
                    },
                ),
                replace(
                    metadata,
                    fields={
                        **metadata.fields,
                        "amount": replace(metadata.fields["amount"], digits=(18, 4)),
                    },
                ),
                replace(metadata, unique_constraints=metadata.unique_constraints[:-1]),
                replace(
                    metadata,
                    unique_constraints=(
                        UniqueConstraintMetadata("other_rule", "UNIQUE(code, status)"),
                    ),
                ),
            ):
                with self.subTest(major=major, change=changed):
                    changed_schema = CompanyCaptureModelSchema.from_model_metadata(
                        major, changed
                    )
                    changed_spec = qualify_company_schema(
                        scope, selection, changed_schema
                    )
                    self.assertEqual(changed_spec.scalars, spec.scalars)
                    self.assertNotEqual(
                        changed_schema.content_hash, schema.content_hash
                    )
                    self.assertNotEqual(changed_spec.schema_hash, spec.schema_hash)
            other_major = 19 if major == 20 else 20
            with self.assertRaises(OdooSourceCaptureConsistencyError):
                qualify_company_schema(
                    scope, selection, replace(schema, odoo_major=other_major)
                )
            with self.assertRaises(OdooSourceCaptureConsistencyError):
                qualify_company_schema(
                    scope, selection, replace(schema, model="x_other.metadata")
                )

    def test_inexact_protected_schema_is_rejected(self):
        schema = CompanyCaptureModelSchema.from_model_metadata(20, _metadata())
        malformed = []
        for key in ("description", "unique_constraints", "fields", "contract_version"):
            payload = json.loads(schema.to_protected_json())
            del payload[key]
            malformed.append(payload)
        for key, value in (
            ("required", 1),
            ("stored", "false"),
            ("digits", [1, False]),
            ("selection", [["x", 8]]),
            ("currency_field", 7),
        ):
            payload = json.loads(schema.to_protected_json())
            payload["fields"][0][key] = value
            malformed.append(payload)
        payload = json.loads(schema.to_protected_json())
        payload["fields"].append(payload["fields"][0])
        malformed.append(payload)
        payload = json.loads(schema.to_protected_json())
        payload["unique_constraints"][0]["definition"] = False
        malformed.append(payload)
        payload = json.loads(schema.to_protected_json())
        payload["contract_version"] = True
        malformed.append(payload)
        for payload in malformed:
            with (
                self.subTest(payload=payload),
                self.assertRaises(OdooSourceCaptureConfigurationError),
            ):
                CompanyCaptureModelSchema.from_protected_json(json.dumps(payload))
        with self.assertRaises(OdooSourceCaptureConfigurationError):
            CompanyCaptureModelSchema.from_protected_json(
                schema.to_protected_json().replace(
                    '"contract_version":1', '"contract_version":1,"contract_version":1'
                )
            )
