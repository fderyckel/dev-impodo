"""Review model-neutral partial membership and possible outside-company effects."""

from __future__ import annotations

import unittest
from dataclasses import replace

from impodo.domain.odoo.company_destination_impact_review import (
    CompanyDestinationDirectIssue,
    CompanyDestinationDirectStatus,
    CompanyDestinationEffectImpactIssue,
    CompanyDestinationEffectImpactStatus,
    CompanyDestinationImpactReviewer,
    CompanyDestinationMembershipContextStatus,
)
from impodo.domain.odoo.company_destination_values import (
    CompanyDestinationMembershipIssue,
    CompanyDestinationMembershipObservation,
    CompanyDestinationScalarRecord,
)
from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityDecision,
    CompanyContextIdentityStatus,
    CompanyLogicalIdentityDecision,
)
from impodo.domain.odoo.company_group_membership_review import (
    CompanyMembershipKind,
    review_company_source_membership,
)
from impodo.domain.odoo.company_group_source_review import review_company_source_values
from impodo.domain.odoo.company_scoped_capture import (
    OdooCapturedCompanyRecord,
    OdooCompanyObservation,
)
from impodo.domain.odoo.company_source_projection import CompanyLogicalRecord
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from tests.domain.odoo import (
    test_company_group_membership_review as membership_fixtures,
)
from tests.domain.odoo import test_company_projection_mapping as mapping_fixtures
from tests.domain.odoo import test_company_source_projection as projection_fixtures


def _inputs(logical, mapping, destination_observations):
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
    records = {}
    for key in contexts:
        mapped = mapping.context_for(key)
        company = mapped.destination_company.company_id
        if company not in destination_observations:
            continue
        observed = destination_observations[company]
        direct = (
            None
            if membership.field_name is None
            else CompanyDestinationMembershipObservation(
                membership.field_name,
                membership.kind,
                observed,
                CompanyDestinationMembershipIssue.MISSING_FIELD
                if observed is None
                else None,
            )
        )
        values = tuple(
            sorted(
                (effect.field_name, observation.value)
                for effect in source.effects
                for observation in effect.observations
                if key in observation.source_context_hashes
            )
        )
        records[key] = CompanyDestinationScalarRecord(
            logical.model.manifest.model,
            logical.model.manifest.dataset_id,
            501,
            key,
            mapped.destination_context_hash,
            mapping.content_hash,
            values,
            (),
            direct,
        )
    return identity, source, membership, records


def _branch_fixture(major):
    _, mapping = mapping_fixtures._fixture(major, (9,))
    field = "x_direct_members"
    relationships = ((field, (9,)),)
    captured = OdooCapturedCompanyRecord(
        985123,
        projection_fixtures._STAMP,
        (("name", "Protected custom record"),),
        relationships,
        (
            OdooCompanyObservation(
                9, (("root_value", "root"), ("site_value", "local")), relationships
            ),
        ),
    )
    model = projection_fixtures._binding(
        mapping.source_scope,
        "x_custom.impact_scope",
        (
            ("name", "char", "SHARED"),
            ("root_value", "char", "ROOT_COMPANY"),
            ("site_value", "char", "COMPANY"),
        ),
        ((field, "many2many", "res.company", None),),
        field,
        (captured,),
    )
    mapping.require_model(model)
    return CompanyLogicalRecord(model, 1, captured), mapping


class CompanyDestinationImpactReviewTests(unittest.TestCase):
    def test_positive_selected_outside_blank_and_unavailable_remain_distinct(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = membership_fixtures._fixture(
                    major, "many2many", (3, 7), ((7, (7,)), (3, (3,)), (9, (3,)))
                )
                inputs = _inputs(logical, mapping, {8: (), 4: (4, 99), 10: None})
                reviewer = CompanyDestinationImpactReviewer(mapping)
                result = reviewer.review(*inputs)
                direct = result.direct
                self.assertEqual(direct.status, CompanyDestinationDirectStatus.PARTIAL)
                self.assertFalse(direct.global_membership_complete)
                self.assertEqual(direct.observed_selected_company_ids, (4,))
                self.assertEqual(direct.observed_outside_company_ids, (99,))
                self.assertEqual(direct.requested_observed_company_ids, (4,))
                self.assertEqual(direct.requested_unobserved_company_ids, (8,))
                self.assertEqual(direct.requested_addition_candidate_ids, (8,))
                self.assertEqual(
                    [item.status for item in direct.contexts],
                    [
                        CompanyDestinationMembershipContextStatus.MEMBER_NOT_OBSERVED,
                        CompanyDestinationMembershipContextStatus.MEMBER_OBSERVED,
                        CompanyDestinationMembershipContextStatus.UNAVAILABLE,
                    ],
                )
                self.assertEqual(direct.contexts[0].company_ids, ())
                self.assertIsNone(direct.contexts[2].company_ids)
                self.assertEqual(
                    direct.contexts[2].unavailable_reason,
                    CompanyDestinationMembershipIssue.MISSING_FIELD,
                )
                self.assertEqual(
                    set(direct.issues),
                    {
                        CompanyDestinationDirectIssue.GLOBAL_MEMBERSHIP_INCOMPLETE,
                        CompanyDestinationDirectIssue.OUTSIDE_SELECTED_MEMBERSHIP_OBSERVED,
                        CompanyDestinationDirectIssue.DIRECT_OBSERVATION_UNAVAILABLE,
                        CompanyDestinationDirectIssue.REQUESTED_MEMBERSHIP_NOT_OBSERVED,
                    },
                )
                (effect,) = result.effects
                self.assertEqual(
                    effect.status,
                    CompanyDestinationEffectImpactStatus.SHARED_SCOPE_UNPROVEN,
                )
                self.assertTrue(effect.requires_external_scope_evidence)
                self.assertEqual(effect.observed_outside_direct_company_ids, (99,))
                self.assertEqual(effect.potential_outside_hierarchy_company_ids, ())
                self.assertEqual(
                    repr(effect), "<CompanyDestinationEffectImpact protected>"
                )
                self.assertEqual(
                    repr(result), "<CompanyDestinationImpactReview protected>"
                )
                self.assertEqual(
                    repr(direct), "<CompanyDestinationDirectMembershipReview protected>"
                )

    def test_all_accessible_members_seen_still_does_not_prove_global_coverage(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = membership_fixtures._fixture(
                    major, "many2many", (3, 7, 9), ((7, (7,)), (3, (3,)), (9, (9,)))
                )
                review = CompanyDestinationImpactReviewer(mapping).review(
                    *_inputs(logical, mapping, {8: (8,), 4: (4,), 10: (10,)})
                )
                self.assertEqual(
                    review.direct.observed_selected_company_ids, (4, 8, 10)
                )
                self.assertEqual(review.direct.requested_addition_candidate_ids, ())
                self.assertFalse(review.direct.global_membership_complete)
                self.assertEqual(
                    review.direct.issues,
                    (CompanyDestinationDirectIssue.GLOBAL_MEMBERSHIP_INCOMPLETE,),
                )
                self.assertTrue(review.effects[0].requires_external_scope_evidence)
                self.assertEqual(
                    review.effects[0].issues,
                    (
                        CompanyDestinationEffectImpactIssue.GLOBAL_EFFECT_COVERAGE_INCOMPLETE,
                    ),
                )

    def test_sparse_branch_root_and_shared_risks_do_not_imply_direct_membership(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = _branch_fixture(major)
                result = CompanyDestinationImpactReviewer(mapping).review(
                    *_inputs(logical, mapping, {10: (4, 99)})
                )
                self.assertEqual(len(result.direct.contexts), 1)
                self.assertEqual(result.direct.observed_selected_company_ids, ())
                self.assertEqual(result.direct.observed_outside_company_ids, (4, 99))
                self.assertEqual(result.direct.requested_addition_candidate_ids, (10,))
                shared, root, company = result.effects
                self.assertEqual(shared.value_scope, OdooCompanyValueScope.SHARED)
                self.assertEqual(shared.potential_outside_hierarchy_company_ids, (4, 8))
                self.assertEqual(root.destination_scope_id, 4)
                self.assertEqual(
                    root.status,
                    CompanyDestinationEffectImpactStatus.ROOT_SCOPE_UNPROVEN,
                )
                self.assertEqual(root.potential_outside_hierarchy_company_ids, (4,))
                self.assertEqual(root.observed_outside_direct_company_ids, (4,))
                self.assertEqual(root.outside_direct_unknown_root_company_ids, (99,))
                self.assertIn(
                    CompanyDestinationEffectImpactIssue.OUTSIDE_ROOT_IMPACT_POSSIBLE,
                    root.issues,
                )
                self.assertIn(
                    CompanyDestinationEffectImpactIssue.OUTSIDE_MEMBER_ROOT_UNKNOWN,
                    root.issues,
                )
                self.assertTrue(root.requires_external_scope_evidence)
                self.assertEqual(company.destination_scope_id, 10)
                self.assertEqual(
                    company.status,
                    CompanyDestinationEffectImpactStatus.COMPANY_CONTEXT_ONLY,
                )
                self.assertFalse(company.requires_external_scope_evidence)
                self.assertEqual(company.issues, ())

    def test_inconsistent_direct_evidence_is_flagged_without_inventing_absence(self):
        for major in (19, 20):
            for kind, values in (
                ("many2many", {8: (4, 8), 4: (), 10: (4,)}),
                ("many2one", {8: (8,), 4: (4,), 10: (4,)}),
            ):
                with self.subTest(major=major, kind=kind):
                    logical, mapping = membership_fixtures._fixture(
                        major, kind, (3,), ((7, ()), (3, (3,)), (9, (3,)))
                    )
                    result = CompanyDestinationImpactReviewer(mapping).review(
                        *_inputs(logical, mapping, values)
                    )
                    self.assertFalse(result.direct.global_membership_complete)
                    self.assertEqual(result.direct.requested_observed_company_ids, (4,))
                    self.assertIn(
                        CompanyDestinationDirectIssue.INCONSISTENT_DIRECT_EVIDENCE,
                        result.direct.issues,
                    )
                    if kind == "many2one":
                        self.assertIsNone(
                            result.direct.requested_addition_candidate_ids
                        )

    def test_missing_blocked_and_no_declared_membership_are_not_complete_proof(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = membership_fixtures._fixture(
                    major, None, (), ((7, ()), (3, ()), (9, ()))
                )
                review = CompanyDestinationImpactReviewer(mapping).review(
                    *_inputs(logical, mapping, {8: (), 4: (), 10: ()})
                )
                self.assertEqual(
                    review.direct.status,
                    CompanyDestinationDirectStatus.NO_DECLARED_MEMBERSHIP,
                )
                self.assertIsNone(review.direct.requested_addition_candidate_ids)
                self.assertFalse(review.direct.global_membership_complete)
                self.assertTrue(review.effects[0].requires_external_scope_evidence)

                logical, mapping = membership_fixtures._fixture(
                    major, "many2many", (3, 7), ((7, (7,)), (3, (3,)))
                )
                reviewer = CompanyDestinationImpactReviewer(mapping)
                identity, source, membership, records = _inputs(
                    logical, mapping, {8: (8,), 4: (4,)}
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
                review = reviewer.review(missing, source, membership, {})
                self.assertFalse(review.existing_target)
                self.assertEqual(
                    review.direct.status,
                    CompanyDestinationDirectStatus.NO_EXISTING_TARGET,
                )
                self.assertEqual(review.direct.contexts, ())
                self.assertFalse(review.direct.global_membership_complete)
                self.assertIsNone(review.direct.requested_addition_candidate_ids)
                self.assertEqual(review.direct.requested_unobserved_company_ids, (4, 8))
                self.assertEqual(
                    review.effects[0].status,
                    CompanyDestinationEffectImpactStatus.NO_EXISTING_TARGET,
                )
                self.assertFalse(review.effects[0].requires_external_scope_evidence)

                first, second = identity.decisions
                blocked = replace(
                    identity,
                    decisions=(first, replace(second, destination_record_id=502)),
                )
                records[second.context_hash] = replace(
                    records[second.context_hash], target_id=502
                )
                review = reviewer.review(blocked, source, membership, records)
                self.assertEqual(
                    review.direct.status,
                    CompanyDestinationDirectStatus.IDENTITY_BLOCKED,
                )
                self.assertFalse(review.existing_target)
                self.assertEqual(review.direct.observed_selected_company_ids, ())
                self.assertIsNone(review.direct.requested_addition_candidate_ids)
                self.assertEqual(
                    [item.target_id for item in review.direct.contexts], [501, 502]
                )
                self.assertEqual(
                    review.effects[0].status,
                    CompanyDestinationEffectImpactStatus.IDENTITY_BLOCKED,
                )

    def test_mismatched_target_context_mapping_and_effect_scope_rejected(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = _branch_fixture(major)
                reviewer = CompanyDestinationImpactReviewer(mapping)
                identity, source, membership, records = _inputs(
                    logical, mapping, {10: (10,)}
                )
                key, record = next(iter(records.items()))
                for altered in (
                    replace(record, target_id=42),
                    replace(record, dataset_id="other-dataset"),
                    replace(record, model="x_custom.other"),
                    replace(record, source_context_hash=content_hash("other source")),
                    replace(
                        record,
                        destination_context_hash=content_hash("other destination"),
                    ),
                    replace(record, mapping_hash=content_hash("other mapping")),
                    replace(
                        record,
                        membership=CompanyDestinationMembershipObservation(
                            "other_members", CompanyMembershipKind.MANY2MANY, (10,)
                        ),
                    ),
                ):
                    with self.assertRaises(MigrationFoundationError):
                        reviewer.review(identity, source, membership, {key: altered})
                with self.assertRaisesRegex(
                    MigrationFoundationError, "binding changed"
                ):
                    reviewer.review(
                        identity,
                        replace(source, mapping_hash=content_hash("drift")),
                        membership,
                        records,
                    )
                shared, root, company = source.effects
                with self.assertRaisesRegex(
                    MigrationFoundationError, "effect scope changed"
                ):
                    reviewer.review(
                        identity,
                        replace(
                            source,
                            effects=(
                                shared,
                                replace(root, destination_scope_id=8),
                                company,
                            ),
                        ),
                        membership,
                        records,
                    )

                # Identity-only evidence cannot be interpreted as a blank membership.
                review = reviewer.review(identity, source, membership, {})
                self.assertEqual(
                    review.direct.contexts[0].status,
                    CompanyDestinationMembershipContextStatus.UNAVAILABLE,
                )
                self.assertIsNone(review.direct.contexts[0].company_ids)
                self.assertFalse(review.direct.global_membership_complete)


if __name__ == "__main__":
    unittest.main()
