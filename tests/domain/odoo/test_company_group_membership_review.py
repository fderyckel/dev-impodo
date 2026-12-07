"""Review generic company membership without widening the protected selection."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime

from impodo.domain.odoo.company_group_membership_review import (
    CompanyMembershipKind,
    CompanySourceMembershipIssue,
    review_company_source_membership,
)
from impodo.domain.odoo.company_scoped_capture import (
    OdooCapturedCompanyRecord,
    OdooCompanyObservation,
)
from impodo.domain.odoo.company_source_projection import CompanyLogicalRecord
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from tests.domain.odoo import test_company_projection_mapping as mapping_fixtures
from tests.domain.odoo import test_company_source_projection as projection_fixtures

_STAMP = datetime(2026, 10, 1, 10, tzinfo=UTC)
_FIELD = "x_member_companies"


def _fixture(major, kind, broad_ids, singleton_memberships, selected_ids=(7, 3, 9)):
    _, mapping = mapping_fixtures._fixture(major, selected_ids)
    if kind is None:
        relationship_rules = ()
        membership_field = None
        broad_relationships = ()
    else:
        relationship_rules = ((_FIELD, kind, "res.company", None),)
        membership_field = _FIELD
        broad_relationships = ((_FIELD, broad_ids),)
    captured = OdooCapturedCompanyRecord(
        985123,
        _STAMP,
        (("name", "Private business record"),),
        broad_relationships,
        tuple(
            OdooCompanyObservation(
                company_id,
                (),
                ((_FIELD, members),) if kind is not None else (),
            )
            for company_id, members in singleton_memberships
        ),
    )
    model = projection_fixtures._binding(
        mapping.source_scope,
        "x_fictional.membership_review",
        (("name", "char", "SHARED"),),
        relationship_rules,
        membership_field,
        (captured,),
    )
    mapping.require_model(model)
    return CompanyLogicalRecord(model, 1, captured), mapping


class CompanyGroupMembershipReviewTests(unittest.TestCase):
    def test_map_only_selected_direct_members_observed_in_their_singletons(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = _fixture(
                    major,
                    "many2many",
                    (3, 7, 10, 99),
                    ((7, (7, 99)), (3, (3, 10)), (9, (3,))),
                )
                result = review_company_source_membership(logical, mapping)
                self.assertEqual(result.origin, logical.origin)
                self.assertEqual(result.mapping_hash, mapping.content_hash)
                self.assertEqual(result.field_name, _FIELD)
                self.assertIs(result.kind, CompanyMembershipKind.MANY2MANY)
                self.assertEqual(result.observed_source_company_ids, (3, 7, 10, 99))
                self.assertEqual(result.requested_destination_company_ids, (4, 8))
                self.assertEqual(result.requested_addition_ids, (4, 8))
                self.assertEqual(result.unmapped_source_company_ids, (10, 99))
                self.assertEqual(
                    result.issues,
                    (CompanySourceMembershipIssue.OUTSIDE_SELECTED_SOURCE_MEMBERSHIP,),
                )
                # Branch visibility does not imply membership. A source ID
                # matching a destination ID numerically also proves nothing.
                self.assertNotIn(10, result.requested_destination_company_ids)
                for claim in result.mapped_memberships:
                    context = mapping.context_for(claim.source_context_hash)
                    self.assertEqual(claim.source_company_id, context.source.company_id)
                    self.assertEqual(
                        claim.destination_context_hash, context.destination_context_hash
                    )
                    self.assertEqual(
                        claim.destination_company_id,
                        context.destination_company.company_id,
                    )
                self._require_partial(result)
                self.assertNotIn("Private business record", repr(result))
                self.assertNotIn(_FIELD, repr(result))

    def test_branch_only_membership_never_promotes_the_root(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = _fixture(
                    major, "many2many", (3,), ((9, (3,)),), selected_ids=(9,)
                )
                result = review_company_source_membership(logical, mapping)
                self.assertEqual(result.observed_source_company_ids, (3,))
                self.assertEqual(result.requested_destination_company_ids, ())
                self.assertEqual(result.unmapped_source_company_ids, (3,))
                self.assertTrue(result.issues)
                self._require_partial(result)
                assigned, mapping = _fixture(
                    major, "many2many", (9,), ((9, (9,)),), selected_ids=(9,)
                )
                result = review_company_source_membership(assigned, mapping)
                self.assertEqual(result.requested_destination_company_ids, (10,))
                self.assertFalse(result.issues)
                self._require_partial(result)

    def test_many2one_assignment_is_never_an_addition_or_replacement(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = _fixture(
                    major, "many2one", (3,), ((3, (3,)), (9, ()))
                )
                assigned = review_company_source_membership(logical, mapping)
                self.assertEqual(assigned.observed_source_company_ids, (3,))
                self.assertEqual(assigned.requested_destination_company_ids, (4,))
                self.assertIs(assigned.kind, CompanyMembershipKind.MANY2ONE)
                self.assertIsNone(assigned.requested_addition_ids)
                self.assertFalse(assigned.issues)
                self._require_partial(assigned)
                outside, mapping = _fixture(major, "many2one", (99,), ((7, (99,)),))
                unavailable = review_company_source_membership(outside, mapping)
                self.assertEqual(unavailable.observed_source_company_ids, (99,))
                self.assertEqual(unavailable.requested_destination_company_ids, ())
                self.assertIsNone(unavailable.requested_addition_ids)
                self.assertEqual(unavailable.unmapped_source_company_ids, (99,))
                self.assertTrue(unavailable.issues)

    def test_no_declared_membership_and_observed_blank_are_not_the_same(self):
        for major in (19, 20):
            for kind in ("many2many", "many2one", None):
                with self.subTest(major=major, kind=kind):
                    logical, mapping = _fixture(
                        major, kind, (), ((7, ()), (3, ()), (9, ()))
                    )
                    result = review_company_source_membership(logical, mapping)
                    if kind is None:
                        self.assertIsNone(result.field_name)
                        self.assertIsNone(result.kind)
                        self.assertIsNone(result.observed_source_company_ids)
                        self.assertIsNone(result.requested_destination_company_ids)
                    else:
                        self.assertEqual(result.observed_source_company_ids, ())
                        self.assertEqual(result.requested_destination_company_ids, ())
                    self.assertEqual(
                        result.requested_addition_ids,
                        () if kind == "many2many" else None,
                    )
                    self.assertFalse(result.issues)
                    self.assertEqual(result.mapped_memberships, ())
                    self._require_partial(result)

    def test_inconsistent_or_changed_membership_evidence_is_rejected(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = _fixture(major, "many2many", (3,), ((3, (3,)),))
                for relationships, message in (
                    ((), "observation is missing"),
                    (((_FIELD, ()),), "observations disagree"),
                    (((_FIELD, (3, 99)),), "observations disagree"),
                ):
                    bad_observation = replace(
                        logical.captured.observations[0], relationships=relationships
                    )
                    tampered = replace(
                        logical,
                        captured=replace(
                            logical.captured, observations=(bad_observation,)
                        ),
                    )
                    with self.assertRaisesRegex(MigrationFoundationError, message):
                        review_company_source_membership(tampered, mapping)
                missing = replace(
                    logical, captured=replace(logical.captured, observations=())
                )
                with self.assertRaisesRegex(
                    MigrationFoundationError,
                    "Selected company membership has no observation",
                ):
                    review_company_source_membership(missing, mapping)
                for modified in (
                    replace(mapping, source_package_hash=content_hash("other source")),
                    replace(
                        mapping,
                        acceptance_request_hash=content_hash("other acceptance"),
                    ),
                ):
                    with self.assertRaisesRegex(
                        MigrationFoundationError, "accepted source and mapping"
                    ):
                        review_company_source_membership(logical, modified)

    def _require_partial(self, result):
        self.assertFalse(result.global_source_membership_complete)
        self.assertFalse(result.destination_membership_complete)
        self.assertFalse(result.destination_root_impact_complete)


if __name__ == "__main__":
    unittest.main()
