"""Review source scalars by metadata-derived destination company effects."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from uuid import uuid4

from impodo.domain.odoo.company import OdooCompanySelection, odoo_company_context_hash
from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.odoo.company_group_source_review import (
    CompanySourceValueIssue,
    review_company_source_values,
)
from impodo.domain.odoo.company_mapping import (
    OdooCompanyMappingPair,
    OdooReviewedCompanyMapping,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_scoped_capture import (
    OdooCapturedCompanyRecord,
    OdooCompanyCaptureSelection,
    OdooCompanyObservation,
    qualify_company_schema,
)
from impodo.domain.odoo.company_source_projection import CompanyLogicalRecord
from impodo.domain.odoo.company_transfer import (
    OdooCompanyHierarchyEntry,
    OdooCompanyTransferAccess,
    OdooCompanyValueScope,
    OdooVerifiedCompanyChoice,
)
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    OdooReadIdentity,
    ProtectedOdooReadContext,
)
from tests.domain.odoo import test_company_projection_mapping as mapping_fixtures
from tests.domain.odoo import test_company_source_projection as fixtures


def _field(name, kind, **overrides):
    return FieldMetadata(
        name,
        kind,
        **{
            "stored": True,
            "company_dependent": False,
            "exportable": True,
            "searchable": True,
            **overrides,
        },
    )


def _qualified_binding(scope, model_name, record):
    fields = {
        "write_date": _field("write_date", "datetime", readonly=True),
        "active": _field("active", "boolean"),
    }
    if model_name == "account.account":
        fields.update(
            {
                "code": _field("code", "char", stored=False),
                "code_store": _field("code_store", "char", company_dependent=True),
                "company_ids": _field(
                    "company_ids", "many2many", relation="res.company"
                ),
                "name": _field("name", "char"),
            }
        )
        selection = OdooCompanyCaptureSelection(model_name, ("active", "code", "name"))
    else:
        fields.update(
            {
                "measure": _field("measure", "integer", stored=False),
                "zone": _field("zone", "char", stored=False),
            }
        )
        selection = OdooCompanyCaptureSelection(
            model_name, ("active", "measure", "zone")
        )
    major = scope.choice.selected.odoo_major
    schema = CompanyCaptureModelSchema.from_model_metadata(
        major, ModelMetadata(model_name, "Fictional reviewed model", fields)
    )
    spec = qualify_company_schema(scope, selection, schema)
    return fixtures._binding(
        scope,
        model_name,
        tuple(
            (rule.projection.name, rule.projection.field_type, rule.scope.value)
            for rule in spec.scalars
        ),
        tuple(
            (rule.name, rule.kind, rule.relation_model, rule.inverse_field)
            for rule in spec.relationships
        ),
        spec.membership_field,
        (record,),
    )


def _choice(major, side, roots, selected):
    """Two branches of distinct roots can map to branches of one root."""
    target = content_hash((side, "target"))
    entries = tuple(
        OdooCompanyHierarchyEntry(
            OdooCompanySelection(target, company, f"Company {company}"),
            parent,
            parent if parent is not None else company,
        )
        for company, parent in roots
    )

    def access(ids):
        return OdooCompanyTransferAccess(
            major,
            OdooReadIdentity(
                target,
                content_hash((side, "principal")),
                content_hash((side, "permissions")),
                odoo_company_context_hash(ids[0], ids),
                ("res.company",),
                fixtures._STAMP.isoformat(),
            ),
            ProtectedOdooReadContext(ids[0], ids),
            tuple(entry for entry in entries if entry.company.company_id in ids),
        )

    return OdooVerifiedCompanyChoice(
        content_hash((side, "database")),
        access(tuple(company for company, _ in roots)),
        access(selected),
    )


def _colliding_root_mapping(major):
    _, baseline = mapping_fixtures._fixture(major)
    source = OdooSourceCompanyScope(
        baseline.source_scope.project_id,
        str(uuid4()),
        content_hash("source generation"),
        _choice(major, "source", ((3, None), (7, None), (9, 3), (11, 7)), (9, 11)),
    )
    destination = _choice(major, "destination", ((4, None), (10, 4), (12, 4)), (10, 12))
    binding = replace(
        baseline.destination_binding, scope_hash=destination.database_scope_hash
    )
    review = OdooReviewedCompanyMapping(
        source,
        binding,
        destination,
        (OdooCompanyMappingPair(9, 10), OdooCompanyMappingPair(11, 12)),
    )
    return CompanyProjectionMapping(
        source,
        baseline.source_package_hash,
        baseline.acceptance_request_hash,
        review,
        binding,
        destination,
        source_scope_hash=source.content_hash,
    )


class CompanyGroupSourceValueReviewTests(unittest.TestCase):
    def test_qualified_account_fields_have_one_shared_and_one_effect_per_root(self):
        for major in (19, 20):
            with self.subTest(major=major):
                _, mapping = mapping_fixtures._fixture(major)
                record = OdooCapturedCompanyRecord(
                    987654321,
                    fixtures._STAMP,
                    (("active", False), ("name", "Fictional protected source name")),
                    (("company_ids", (3, 7, 99)),),
                    (
                        OdooCompanyObservation(
                            7, (("code", "411000"),), (("company_ids", (7,)),)
                        ),
                        OdooCompanyObservation(
                            3, (("code", "400000"),), (("company_ids", (3,)),)
                        ),
                        OdooCompanyObservation(
                            9, (("code", "400000"),), (("company_ids", (3,)),)
                        ),
                    ),
                )
                model = _qualified_binding(
                    mapping.source_scope, "account.account", record
                )
                mapping.require_model(model)
                logical = CompanyLogicalRecord(model, 1, record)
                review = review_company_source_values(logical, mapping)
                self.assertEqual(review.origin, logical.origin)
                self.assertEqual(review.mapping_hash, mapping.content_hash)
                self.assertEqual(review, review_company_source_values(logical, mapping))
                self.assertFalse(review.has_blocking_issues)
                active, south, north, name = review.effects
                self.assertEqual(
                    [
                        (
                            effect.field_name,
                            effect.value_scope,
                            effect.destination_scope_id,
                        )
                        for effect in review.effects
                    ],
                    [
                        ("active", OdooCompanyValueScope.SHARED, None),
                        ("code", OdooCompanyValueScope.ROOT_COMPANY, 8),
                        ("code", OdooCompanyValueScope.ROOT_COMPANY, 4),
                        ("name", OdooCompanyValueScope.SHARED, None),
                    ],
                )
                self.assertIs(active.proposed_value, False)
                self.assertEqual(name.proposed_value, "Fictional protected source name")
                self.assertIs(active.source_context_hashes, name.source_context_hashes)
                self.assertEqual(len(active.observations), 1)
                self.assertEqual(active.source_context_hashes, logical.visible_contexts)
                self.assertEqual(south.proposed_value, "411000")
                self.assertEqual(north.proposed_value, "400000")
                self.assertEqual(len(north.observations), 1)
                self.assertEqual(
                    north.source_context_hashes, logical.visible_contexts[1:]
                )
                self.assertEqual(repr(review), "<CompanySourceValueReview protected>")
                self.assertEqual(repr(north), "<CompanySourceValueEffect protected>")
                self.assertEqual(
                    repr(north.observations[0]),
                    "<CompanySourceValueObservation protected>",
                )

    def test_custom_model_review_preserves_zero_false_blank_and_sparse_visibility(self):
        for major in (19, 20):
            with self.subTest(major=major):
                _, mapping = mapping_fixtures._fixture(major)
                record = OdooCapturedCompanyRecord(
                    9012345,
                    fixtures._STAMP,
                    (("active", False),),
                    (),
                    (
                        OdooCompanyObservation(
                            7, (("measure", 0), ("zone", "South")), ()
                        ),
                        OdooCompanyObservation(9, (("measure", 3), ("zone", None)), ()),
                    ),
                )
                model = _qualified_binding(
                    mapping.source_scope, "x_custom.measure", record
                )
                logical = CompanyLogicalRecord(model, 1, record)
                review = review_company_source_values(logical, mapping)
                self.assertFalse(review.has_blocking_issues)
                active, south_value, branch_value, south_zone, branch_zone = (
                    review.effects
                )
                self.assertIs(active.proposed_value, False)
                self.assertEqual(active.source_context_hashes, logical.visible_contexts)
                self.assertEqual(south_value.destination_scope_id, 8)
                self.assertEqual(south_value.proposed_value, 0)
                self.assertEqual(branch_value.destination_scope_id, 10)
                self.assertEqual(branch_value.proposed_value, 3)
                self.assertEqual(south_zone.proposed_value, "South")
                self.assertIsNone(branch_zone.proposed_value)
                self.assertEqual(branch_zone.value_scope, OdooCompanyValueScope.COMPANY)
                self.assertNotIn(
                    4, [effect.destination_scope_id for effect in review.effects]
                )

    def test_distinct_source_roots_mapped_into_one_root_keep_conflicting_values(self):
        for major, model_name in product(
            (19, 20), ("account.account", "x_custom.root")
        ):
            with self.subTest(major=major, model=model_name):
                mapping = _colliding_root_mapping(major)
                membership = (
                    (("company_ids", (9, 11)),)
                    if model_name == "account.account"
                    else ()
                )
                shared = (
                    (("active", True), ("name", "Fictional account"))
                    if membership
                    else ()
                )
                record = OdooCapturedCompanyRecord(
                    9012345,
                    fixtures._STAMP,
                    shared,
                    membership,
                    (
                        OdooCompanyObservation(9, (("code", "400000"),), membership),
                        OdooCompanyObservation(11, (("code", "411000"),), membership),
                    ),
                )
                model = (
                    _qualified_binding(mapping.source_scope, model_name, record)
                    if membership
                    else fixtures._binding(
                        mapping.source_scope,
                        model_name,
                        (("code", "char", "ROOT_COMPANY"),),
                        (),
                        None,
                        (record,),
                    )
                )
                logical = CompanyLogicalRecord(model, 1, record)
                review = review_company_source_values(logical, mapping)
                (root,) = tuple(
                    effect for effect in review.effects if effect.field_name == "code"
                )
                self.assertTrue(review.has_blocking_issues)
                self.assertEqual(root.destination_scope_id, 4)
                self.assertEqual(
                    root.issues, (CompanySourceValueIssue.CONFLICTING_ROOT_VALUES,)
                )
                self.assertEqual(root.source_context_hashes, logical.visible_contexts)
                self.assertEqual(
                    [item.value for item in root.observations], ["400000", "411000"]
                )
                self.assertEqual(
                    [item.source_context_hashes for item in root.observations],
                    [(logical.visible_contexts[0],), (logical.visible_contexts[1],)],
                )
                with self.assertRaisesRegex(MigrationFoundationError, "review issues"):
                    _ = root.proposed_value

    def test_blank_root_intent_is_blocked_but_branch_context_is_not_promoted(self):
        for major, blank in product((19, 20), (None, "", "   ")):
            with self.subTest(major=major, blank=blank):
                _, mapping = mapping_fixtures._fixture(major, (9,))
                record = OdooCapturedCompanyRecord(
                    9012345,
                    fixtures._STAMP,
                    (("active", True), ("name", "Fictional account")),
                    (("company_ids", (3,)),),
                    (
                        OdooCompanyObservation(
                            9, (("code", blank),), (("company_ids", (3,)),)
                        ),
                    ),
                )
                model = _qualified_binding(
                    mapping.source_scope, "account.account", record
                )
                logical = CompanyLogicalRecord(model, 1, record)
                review = review_company_source_values(logical, mapping)
                _, root, _ = review.effects
                self.assertTrue(review.has_blocking_issues)
                self.assertEqual(
                    root.issues, (CompanySourceValueIssue.BLANK_ROOT_VALUE,)
                )
                self.assertEqual(root.destination_scope_id, 4)
                self.assertEqual(
                    root.source_context_hashes, (odoo_company_context_hash(9, (9,)),)
                )
                self.assertEqual(root.observations[0].value, blank)
                self.assertEqual(
                    mapping.context_for(
                        root.source_context_hashes[0]
                    ).destination_company.company_id,
                    10,
                )
                with self.assertRaises(MigrationFoundationError):
                    _ = root.proposed_value

    def test_equal_root_values_and_typed_false_are_not_blocked(self):
        for major in (19, 20):
            mapping = _colliding_root_mapping(major)
            record = OdooCapturedCompanyRecord(
                9012345,
                fixtures._STAMP,
                (),
                (),
                tuple(
                    OdooCompanyObservation(
                        company, (("active", False), ("level", 0)), ()
                    )
                    for company in (9, 11)
                ),
            )
            model = fixtures._binding(
                mapping.source_scope,
                "x_custom.root",
                (
                    ("active", "boolean", "ROOT_COMPANY"),
                    ("level", "integer", "ROOT_COMPANY"),
                ),
                (),
                None,
                (record,),
            )
            logical = CompanyLogicalRecord(model, 1, record)
            review = review_company_source_values(logical, mapping)
            self.assertFalse(review.has_blocking_issues)
            active, level = review.effects
            self.assertIs(active.proposed_value, False)
            self.assertEqual(level.proposed_value, 0)
            self.assertEqual(active.source_context_hashes, logical.visible_contexts)
            self.assertEqual(len(active.observations), 1)

    def test_changed_mapping_or_incomplete_observations_are_rejected(self):
        _, mapping = mapping_fixtures._fixture(19, (9,))
        _, other_mapping = mapping_fixtures._fixture(19, (9,))
        record = OdooCapturedCompanyRecord(
            9012345,
            fixtures._STAMP,
            (),
            (),
            (OdooCompanyObservation(9, (("code", "400000"),), ()),),
        )
        model = fixtures._binding(
            mapping.source_scope,
            "x_custom.root",
            (("code", "char", "ROOT_COMPANY"),),
            (),
            None,
            (record,),
        )
        logical = CompanyLogicalRecord(model, 1, record)
        with self.assertRaisesRegex(MigrationFoundationError, "source and mapping"):
            review_company_source_values(logical, other_mapping)
        for incomplete in (
            replace(record, observations=()),
            replace(record, observations=(OdooCompanyObservation(9, (), ()),)),
            replace(record, observations=record.observations * 2),
        ):
            with self.assertRaisesRegex(MigrationFoundationError, "incomplete"):
                review_company_source_values(
                    CompanyLogicalRecord(model, 1, incomplete), mapping
                )
