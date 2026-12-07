"""Compare protected singleton evidence without assuming global effects are safe."""

from __future__ import annotations

import unittest
from dataclasses import replace

from impodo.domain.odoo.company_destination_impact_review import (
    CompanyDestinationImpactReviewer,
)

from impodo.domain.odoo.company_destination_values import (
    CompanyDestinationMembershipObservation,
    CompanyDestinationScalarIssue,
    CompanyDestinationScalarRecord,
)
from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityDecision,
    CompanyContextIdentityStatus,
    CompanyLogicalIdentityDecision,
)
from impodo.domain.odoo.company_group_membership_review import (
    review_company_source_membership,
)
from impodo.domain.odoo.company_group_source_review import review_company_source_values
from impodo.domain.odoo.company_group_value_review import (
    CompanyScalarComparisonStatus,
    compare_company_logical_values,
)
from impodo.domain.project.foundation import MigrationFoundationError
from tests.domain.odoo import test_company_group_membership_review as fixtures


class CompanyGroupValueReviewTests(unittest.TestCase):
    def _inputs(self, major, kind=None):
        logical, mapping = fixtures._fixture(
            major, kind, (), ((7, ()), (3, ()), (9, ()))
        )
        source = review_company_source_values(logical, mapping)
        membership = review_company_source_membership(logical, mapping)
        contexts = logical.visible_contexts
        identity = CompanyLogicalIdentityDecision(
            logical.origin,
            tuple(
                CompanyContextIdentityDecision(
                    key, CompanyContextIdentityStatus.MATCHED, 501
                )
                for key in contexts
            ),
        )
        records = {
            key: CompanyDestinationScalarRecord(
                logical.model.manifest.model,
                logical.model.manifest.dataset_id,
                501,
                key,
                mapping.context_for(key).destination_context_hash,
                mapping.content_hash,
                (("name", logical.shared_values[0][1]),),
                (),
                membership=(
                    CompanyDestinationMembershipObservation(
                        membership.field_name, membership.kind, (), None
                    )
                    if membership.field_name is not None
                    else None
                ),
            )
            for key in contexts
        }
        return (
            identity,
            source,
            membership,
            records,
            CompanyDestinationImpactReviewer(mapping),
        )

    def test_shared_observations_and_incomplete_destination_scope(self):
        for major in (19, 20):
            with self.subTest(major=major):
                identity, source, membership, records, impacts = self._inputs(major)
                review = compare_company_logical_values(
                    identity, source, membership, records, impacts
                )
                self.assertFalse(review.has_blocking_issues)
                (effect,) = review.effects
                (comparison,) = effect.comparisons
                self.assertEqual(
                    comparison.status, CompanyScalarComparisonStatus.UNCHANGED
                )
                self.assertEqual(len(comparison.source_context_hashes), 3)
                first = next(iter(records))
                records[first] = replace(
                    records[first], values=(("name", "Different"),)
                )
                review = compare_company_logical_values(
                    identity, source, membership, records, impacts
                )
                self.assertTrue(review.requires_destination_impact_check)
                self.assertTrue(review.has_blocking_issues)
                self.assertTrue(review.effects[0].inconsistent_destination_value)
                self.assertEqual(
                    {item.status for item in review.effects[0].comparisons},
                    {
                        CompanyScalarComparisonStatus.UNCHANGED,
                        CompanyScalarComparisonStatus.DIFFERENT,
                    },
                )

    def test_unavailable_and_missing_do_not_become_blank(self):
        for major in (19, 20):
            with self.subTest(major=major):
                identity, source, membership, records, impacts = self._inputs(
                    major, "many2many"
                )
                self.assertTrue(
                    compare_company_logical_values(
                        identity, source, membership, records, impacts
                    ).requires_destination_membership_check
                )
                first, second, *_ = records
                records[first] = replace(
                    records[first],
                    values=(),
                    unavailable_reasons=(
                        ("name", CompanyDestinationScalarIssue.MISSING_FIELD),
                    ),
                )
                records[second] = replace(records[second], values=(("name", None),))
                review = compare_company_logical_values(
                    identity, source, membership, records, impacts
                )
                self.assertTrue(review.has_blocking_issues)
                found = {item.status: item for item in review.effects[0].comparisons}
                self.assertEqual(
                    found[CompanyScalarComparisonStatus.UNAVAILABLE].unavailable_reason,
                    CompanyDestinationScalarIssue.MISSING_FIELD,
                )
                self.assertIsNone(
                    found[CompanyScalarComparisonStatus.DIFFERENT].destination_value
                )
                missing = replace(
                    identity,
                    decisions=tuple(
                        CompanyContextIdentityDecision(
                            item.context_hash, CompanyContextIdentityStatus.MISSING
                        )
                        for item in identity.decisions
                    ),
                )
                review = compare_company_logical_values(
                    missing, source, membership, {}, impacts
                )
                (comparison,) = review.effects[0].comparisons
                self.assertEqual(
                    comparison.status, CompanyScalarComparisonStatus.TARGET_MISSING
                )
                with self.assertRaises(MigrationFoundationError):
                    compare_company_logical_values(
                        missing, source, membership, records, impacts
                    )
                collapsed = replace(identity, collapsed=True)
                review = compare_company_logical_values(
                    collapsed, source, membership, records, impacts
                )
                self.assertTrue(review.has_blocking_issues)
                self.assertTrue(
                    all(
                        item.status is CompanyScalarComparisonStatus.IDENTITY_BLOCKED
                        for item in review.effects[0].comparisons
                    )
                )


if __name__ == "__main__":
    unittest.main()
