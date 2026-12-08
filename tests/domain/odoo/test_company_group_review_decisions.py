"""Keep group review intentions distinct from writes and observed equality."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import date

from impodo.domain.odoo.company_destination_impact_review import (
    CompanyDestinationImpactReviewer,
)
from impodo.domain.odoo.company_destination_values import CompanyDestinationScalarIssue
from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityDecision,
    CompanyContextIdentityStatus,
)
from impodo.domain.odoo.company_group_review_decisions import (
    CompanyLogicalReviewStatus,
    CompanyReviewEffectAction,
    CompanyReviewIssue,
    CompanyReviewKeepChoices,
    CompanyReviewMembershipAction,
    review_company_logical_decision,
)
from impodo.domain.odoo.company_group_value_review import (
    CompanyScalarComparisonStatus,
    compare_company_logical_values,
)
from impodo.domain.odoo.company_scoped_capture import (
    OdooCapturedCompanyRecord,
    OdooCompanyObservation,
)
from impodo.domain.odoo.company_source_projection import CompanyLogicalRecord
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.workspace.destination_matching import (
    DESTINATION_HIERARCHY_UPDATE_HANDLINGS,
)
from tests.domain.odoo import (
    test_company_destination_impact_review as impact_fixtures,
)
from tests.domain.odoo import (
    test_company_group_membership_review as membership_fixtures,
)
from tests.domain.odoo import test_company_projection_mapping as mapping_fixtures
from tests.domain.odoo import test_company_source_projection as projection_fixtures


def _review(
    logical,
    mapping,
    observations,
    *,
    changes=None,
    unavailable=None,
    missing=False,
    collapsed=False,
):
    identity, source, membership, records = impact_fixtures._inputs(
        logical, mapping, observations
    )
    if missing:
        identity = replace(
            identity,
            decisions=tuple(
                CompanyContextIdentityDecision(
                    item.context_hash, CompanyContextIdentityStatus.MISSING
                )
                for item in identity.decisions
            ),
        )
        records = {}
    if collapsed:
        identity = replace(identity, collapsed=True)
    for key, record in tuple(records.items()):
        values = dict(record.values)
        values.update(changes or {})
        reasons = ()
        if unavailable:
            values.pop(unavailable)
            reasons = ((unavailable, CompanyDestinationScalarIssue.MISSING_FIELD),)
        records[key] = replace(
            record, values=tuple(sorted(values.items())), unavailable_reasons=reasons
        )
    return compare_company_logical_values(
        identity,
        source,
        membership,
        records,
        CompanyDestinationImpactReviewer(mapping),
    )


def _by_field(decision):
    return {item.comparison.effect.field_name: item for item in decision.effects}


class CompanyGroupReviewDecisionTests(unittest.TestCase):
    def test_keep_shared_root_effects_and_only_propose_company_update(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = impact_fixtures._branch_fixture(major)
                review = _review(
                    logical,
                    mapping,
                    {10: (10, 99)},
                    changes={
                        "name": "Different shared",
                        "root_value": "Different root",
                        "site_value": "Different site",
                    },
                )
                before = review_company_logical_decision(review, "transfer")
                fields = _by_field(before)
                self.assertEqual(before.status, CompanyLogicalReviewStatus.BLOCKED)
                self.assertIn(CompanyReviewIssue.ROOT_IMPACT_UNPROVEN, before.issues)
                self.assertIn(CompanyReviewIssue.SHARED_IMPACT_UNPROVEN, before.issues)
                self.assertEqual(
                    review.impact.direct.observed_outside_company_ids, (99,)
                )
                self.assertEqual(
                    fields["site_value"].action,
                    CompanyReviewEffectAction.UPDATE_CANDIDATE,
                )
                self.assertEqual(
                    before.membership.action,
                    CompanyReviewMembershipAction.PRESERVE_OBSERVED,
                )
                self.assertIsNone(before.membership.create_company_ids)
                choices = CompanyReviewKeepChoices(
                    before.comparison_hash,
                    (fields["name"].effect_key, fields["root_value"].effect_key),
                )
                after = review_company_logical_decision(
                    review, "transfer", choices=choices
                )
                self.assertEqual(
                    after.status, CompanyLogicalReviewStatus.UPDATE_CANDIDATE
                )
                self.assertEqual(after.comparison_hash, before.comparison_hash)
                self.assertNotEqual(after.decision_hash, before.decision_hash)
                self.assertFalse(after.issues)
                for kept in ("name", "root_value"):
                    field = _by_field(after)[kept]
                    self.assertEqual(
                        field.action, CompanyReviewEffectAction.KEEP_DESTINATION
                    )
                    self.assertEqual(
                        field.comparison.comparisons[0].status,
                        CompanyScalarComparisonStatus.DIFFERENT,
                    )
                self.assertEqual(
                    after,
                    review_company_logical_decision(
                        review, "transfer", choices=choices
                    ),
                )
                self.assertEqual(
                    repr(after), "<CompanyLogicalReviewDecision protected>"
                )
                self.assertEqual(
                    repr(after.effects[0]), "<CompanyReviewEffectDecision protected>"
                )
                self.assertEqual(
                    repr(after.membership),
                    "<CompanyReviewMembershipDecision protected>",
                )
                self.assertEqual(repr(choices), "<CompanyReviewKeepChoices protected>")

    def test_no_mutation_policies_and_unavailable_keep_never_claim_equality(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = membership_fixtures._fixture(
                    major, None, (), ((7, ()), (3, ()), (9, ()))
                )
                review = _review(
                    logical, mapping, {8: (), 4: (), 10: ()}, unavailable="name"
                )
                before = review_company_logical_decision(review, "transfer")
                self.assertEqual(before.status, CompanyLogicalReviewStatus.BLOCKED)
                self.assertIn(
                    CompanyReviewIssue.DESTINATION_SCALAR_UNAVAILABLE, before.issues
                )
                choices = CompanyReviewKeepChoices(
                    before.comparison_hash, (before.effects[0].effect_key,)
                )
                keep = review_company_logical_decision(
                    review, "transfer", choices=choices
                )
                self.assertEqual(keep.status, CompanyLogicalReviewStatus.REUSE)
                self.assertEqual(
                    keep.effects[0].action, CompanyReviewEffectAction.KEEP_DESTINATION
                )
                self.assertEqual(
                    keep.effects[0].comparison.comparisons[0].status,
                    CompanyScalarComparisonStatus.UNAVAILABLE,
                )
                for policy in ("reuse_only", "reference_only", "reuse_or_create"):
                    reused = review_company_logical_decision(review, policy)
                    self.assertEqual(reused.status, CompanyLogicalReviewStatus.REUSE)
                    self.assertEqual(
                        reused.effects[0].action,
                        CompanyReviewEffectAction.KEEP_DESTINATION,
                    )
                blank = _review(
                    logical, mapping, {8: (), 4: (), 10: ()}, changes={"name": None}
                )
                proposed = review_company_logical_decision(blank, "transfer")
                self.assertIn(
                    CompanyReviewIssue.SHARED_IMPACT_UNPROVEN, proposed.issues
                )
                self.assertNotIn(
                    CompanyReviewIssue.DESTINATION_SCALAR_UNAVAILABLE, proposed.issues
                )

    def test_existing_membership_additions_or_reassignment_never_proposed(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = membership_fixtures._fixture(
                    major, "many2many", (3, 7), ((7, (7,)), (3, (3,)), (9, (3,)))
                )
                review = _review(logical, mapping, {8: (), 4: (4, 99), 10: None})
                before = review_company_logical_decision(review, "transfer")
                self.assertEqual(
                    before.membership.action, CompanyReviewMembershipAction.BLOCKED
                )
                self.assertIn(
                    CompanyReviewIssue.MEMBERSHIP_ADDITION_UNQUALIFIED, before.issues
                )
                self.assertIn(
                    CompanyReviewIssue.DESTINATION_MEMBERSHIP_UNAVAILABLE, before.issues
                )
                keep = review_company_logical_decision(
                    review,
                    "transfer",
                    choices=CompanyReviewKeepChoices(
                        before.comparison_hash, keep_membership=True
                    ),
                )
                self.assertEqual(keep.status, CompanyLogicalReviewStatus.REUSE)
                self.assertEqual(
                    keep.membership.action,
                    CompanyReviewMembershipAction.KEEP_DESTINATION,
                )
                self.assertIsNone(keep.membership.create_company_ids)
                self.assertFalse(keep.issues)
                logical, mapping = membership_fixtures._fixture(
                    major, "many2one", (3,), ((3, (3,)), (9, (3,)))
                )
                reassignment = _review(logical, mapping, {4: (10,), 10: (10,)})
                result = review_company_logical_decision(reassignment, "transfer")
                self.assertIn(
                    CompanyReviewIssue.MEMBERSHIP_REASSIGNMENT_UNQUALIFIED,
                    result.issues,
                )
                self.assertIn(
                    CompanyReviewIssue.MEMBERSHIP_DIFFERENCE_REQUIRES_KEEP,
                    result.issues,
                )
                self.assertIsNone(result.membership.create_company_ids)

    def test_missing_requires_explicit_selected_membership_and_root_intent(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = impact_fixtures._branch_fixture(major)
                missing = _review(logical, mapping, {}, missing=True)
                for policy in ("transfer", "reuse_or_create"):
                    decision = review_company_logical_decision(missing, policy)
                    self.assertEqual(
                        decision.status, CompanyLogicalReviewStatus.CREATE_CANDIDATE
                    )
                    self.assertEqual(decision.membership.create_company_ids, (10,))
                    self.assertTrue(
                        all(
                            item.action is CompanyReviewEffectAction.CREATE_CANDIDATE
                            for item in decision.effects
                        )
                    )
                    with self.assertRaisesRegex(
                        MigrationFoundationError, "no values to keep"
                    ):
                        review_company_logical_decision(
                            missing,
                            policy,
                            choices=CompanyReviewKeepChoices(
                                decision.comparison_hash, keep_membership=True
                            ),
                        )
                for policy in ("reference_only", "reuse_only"):
                    blocked = review_company_logical_decision(missing, policy)
                    self.assertEqual(blocked.status, CompanyLogicalReviewStatus.BLOCKED)
                    self.assertIn(
                        CompanyReviewIssue.DESTINATION_REQUIRED_EXISTING, blocked.issues
                    )
                    self.assertIsNone(blocked.membership.create_company_ids)
                observation = replace(
                    logical.captured.observations[0],
                    values=(("root_value", ""), ("site_value", "local")),
                )
                blank_root = replace(
                    logical,
                    captured=replace(logical.captured, observations=(observation,)),
                )
                result = review_company_logical_decision(
                    _review(blank_root, mapping, {}, missing=True), "transfer"
                )
                self.assertIn(
                    CompanyReviewIssue.SOURCE_EFFECT_UNRESOLVED, result.issues
                )
                self.assertEqual(result.status, CompanyLogicalReviewStatus.BLOCKED)
                matched_blank = _review(blank_root, mapping, {10: (10,)})
                pending = review_company_logical_decision(matched_blank, "transfer")
                self.assertIn(
                    CompanyReviewIssue.SOURCE_EFFECT_UNRESOLVED, pending.issues
                )
                kept = review_company_logical_decision(
                    matched_blank,
                    "transfer",
                    choices=CompanyReviewKeepChoices(
                        pending.comparison_hash,
                        (_by_field(pending)["root_value"].effect_key,),
                    ),
                )
                self.assertEqual(kept.status, CompanyLogicalReviewStatus.REUSE)
                self.assertFalse(kept.issues)
                for broad, visible, issue in (
                    ((), ((9, ()),), CompanyReviewIssue.CREATE_MEMBERSHIP_NOT_EXPLICIT),
                    ((3,), ((9, (3,)),), CompanyReviewIssue.SOURCE_MEMBERSHIP_UNMAPPED),
                ):
                    source, mapping = membership_fixtures._fixture(
                        major, "many2many", broad, visible, selected_ids=(9,)
                    )
                    blocked = review_company_logical_decision(
                        _review(source, mapping, {}, missing=True), "transfer"
                    )
                    self.assertEqual(blocked.status, CompanyLogicalReviewStatus.BLOCKED)
                    self.assertIn(issue, blocked.issues)
                    self.assertIsNone(blocked.membership.create_company_ids)

    def test_stale_unknown_duplicate_keeps_and_ordinary_only_policy_rejected(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = impact_fixtures._branch_fixture(major)
                first = _review(
                    logical, mapping, {10: (10,)}, changes={"name": "First"}
                )
                initial = review_company_logical_decision(first, "transfer")
                key = _by_field(initial)["name"].effect_key
                choices = CompanyReviewKeepChoices(initial.comparison_hash, (key,))
                second = _review(
                    logical, mapping, {10: (10,)}, changes={"name": "Second"}
                )
                for changed, policy, selected in (
                    (second, "transfer", choices),
                    (first, "reference_only", choices),
                    (
                        first,
                        "transfer",
                        CompanyReviewKeepChoices(
                            initial.comparison_hash, (content_hash("unrelated"),)
                        ),
                    ),
                ):
                    with self.assertRaisesRegex(
                        MigrationFoundationError, "stale or unknown"
                    ):
                        review_company_logical_decision(
                            changed, policy, choices=selected
                        )
                with self.assertRaises(MigrationFoundationError):
                    CompanyReviewKeepChoices(initial.comparison_hash, (key, key))
                for hierarchy_policy in DESTINATION_HIERARCHY_UPDATE_HANDLINGS:
                    with self.assertRaisesRegex(MigrationFoundationError, "handling"):
                        review_company_logical_decision(first, hierarchy_policy)
                with self.assertRaisesRegex(
                    MigrationFoundationError, "evidence binding"
                ):
                    review_company_logical_decision(
                        replace(first, effects=()), "transfer"
                    )
                changed_membership = _review(
                    logical, mapping, {10: (10, 99)}, changes={"name": "First"}
                )
                with self.assertRaisesRegex(
                    MigrationFoundationError, "stale or unknown"
                ):
                    review_company_logical_decision(
                        changed_membership, "transfer", choices=choices
                    )

    def test_identity_blocked_remains_blocked_even_with_keep_or_reuse(self):
        for major in (19, 20):
            with self.subTest(major=major):
                logical, mapping = impact_fixtures._branch_fixture(major)
                review = _review(logical, mapping, {10: (10,)}, collapsed=True)
                initial = review_company_logical_decision(review, "transfer")
                choices = CompanyReviewKeepChoices(
                    initial.comparison_hash,
                    tuple(item.effect_key for item in initial.effects),
                    keep_membership=True,
                )
                for result in (
                    review_company_logical_decision(review, "reference_only"),
                    review_company_logical_decision(
                        review, "transfer", choices=choices
                    ),
                ):
                    self.assertEqual(result.status, CompanyLogicalReviewStatus.BLOCKED)
                    self.assertIn(CompanyReviewIssue.IDENTITY_BLOCKED, result.issues)
                    self.assertTrue(
                        all(
                            item.action is CompanyReviewEffectAction.BLOCKED
                            for item in result.effects
                        )
                    )
                    self.assertIsNone(result.membership.create_company_ids)

    def test_typed_source_and_destination_values_bind_deterministically(self):
        for major in (19, 20):
            with self.subTest(major=major):
                _, mapping = mapping_fixtures._fixture(major, (9,))
                captured = OdooCapturedCompanyRecord(
                    985123,
                    projection_fixtures._STAMP,
                    (
                        ("active", False),
                        ("due_date", date(2026, 11, 1)),
                        ("name", None),
                    ),
                    (),
                    (OdooCompanyObservation(9, (), ()),),
                )
                model = projection_fixtures._binding(
                    mapping.source_scope,
                    "x_custom.typed_review",
                    (
                        ("active", "boolean", "SHARED"),
                        ("due_date", "date", "SHARED"),
                        ("name", "char", "SHARED"),
                    ),
                    (),
                    None,
                    (captured,),
                )
                mapping.require_model(model)
                logical = CompanyLogicalRecord(model, 1, captured)
                equal = review_company_logical_decision(
                    _review(logical, mapping, {10: ()}), "transfer"
                )
                self.assertEqual(equal.status, CompanyLogicalReviewStatus.UNCHANGED)
                self.assertTrue(
                    all(
                        item.action is CompanyReviewEffectAction.UNCHANGED
                        for item in equal.effects
                    )
                )
                changed = review_company_logical_decision(
                    _review(
                        logical,
                        mapping,
                        {10: ()},
                        changes={"active": True, "due_date": date(2026, 11, 2)},
                    ),
                    "transfer",
                )
                self.assertNotEqual(equal.comparison_hash, changed.comparison_hash)
                self.assertEqual(changed.status, CompanyLogicalReviewStatus.BLOCKED)


if __name__ == "__main__":
    unittest.main()
