"""Group identity decisions retain protected origin and sparse visibility."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product

from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityDecision,
    CompanyContextIdentityStatus,
    CompanyGroupIdentityReconciler,
    CompanyLogicalIdentityIssue,
    CompanyLogicalIdentityStatus,
)
from impodo.domain.odoo.company_scoped_capture import (
    OdooCapturedCompanyRecord,
    OdooCompanyObservation,
)
from impodo.domain.odoo.company_source_projection import CompanyLogicalRecord
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationIdentityRowEvidence,
    DestinationIdentityStatus,
)
from tests.domain.odoo import test_company_source_projection as fixtures


class CompanyGroupIdentityTests(unittest.TestCase):
    def _model(
        self, major, visibility, *, name="x_custom.measure", selected_ids=(7, 3, 9)
    ):
        records = tuple(
            OdooCapturedCompanyRecord(
                9123400 + index,
                fixtures._STAMP,
                (("name", "Fictional confidential description"),),
                (),
                tuple(
                    OdooCompanyObservation(
                        company, (("code", f"KEY{index}-{company}"),), ()
                    )
                    for company in companies
                ),
            )
            for index, companies in enumerate(visibility, 1)
        )
        binding = fixtures._binding(
            fixtures._scope(major, selected_ids),
            name,
            (("code", "char", "COMPANY"), ("name", "char", "SHARED")),
            (),
            None,
            records,
        )
        return binding, tuple(
            CompanyLogicalRecord(binding, i, record)
            for i, record in enumerate(records, 1)
        )

    @staticmethod
    def _decision(contexts, company, status, target=None):
        return CompanyContextIdentityDecision(contexts[company], status, target)

    def test_sparse_visibility_distinguishes_matched_missing_blank_and_unresolved(self):
        statuses = CompanyContextIdentityStatus
        result = CompanyLogicalIdentityStatus
        issue = CompanyLogicalIdentityIssue
        for major, name in product((19, 20), ("account.account", "x_custom.measure")):
            with self.subTest(major=major, name=name):
                model, logical = self._model(
                    major, ((7, 3, 9), (3, 9), (7,), (7, 3), (3, 9), (7,)), name=name
                )
                contexts = {
                    item.company_id: item.context_hash for item in model.contexts
                }
                decisions = (
                    (
                        (9, statuses.MATCHED, 9000001),
                        (7, statuses.MATCHED, 9000001),
                        (3, statuses.MATCHED, 9000001),
                    ),
                    ((3, statuses.MISSING), (9, statuses.MISSING)),
                    ((7, statuses.BLANK),),
                    ((7, statuses.AMBIGUOUS), (3, statuses.UNRESOLVED)),
                    ((3, statuses.MATCHED, 9000005), (9, statuses.MISSING)),
                    ((7, statuses.SOURCE_DUPLICATE),),
                )
                reconcile = CompanyGroupIdentityReconciler(model)
                lightweight = CompanyGroupIdentityReconciler(model)
                for record, outcomes in zip(logical, decisions, strict=True):
                    checked = tuple(
                        self._decision(contexts, *outcome) for outcome in outcomes
                    )
                    reconcile.add(record, checked)
                    lightweight.add_origin(
                        record.origin, record.visible_contexts, checked
                    )
                rows = reconcile.finish()
                self.assertEqual(lightweight.finish(), rows)
                self.assertIs(reconcile.finish(), rows)
                self.assertEqual(rows[0].status, result.MATCHED)
                self.assertEqual(rows[0].destination_record_id, 9000001)
                self.assertEqual(rows[0].decisions[0].context_hash, contexts[7])
                self.assertEqual(rows[1].status, result.MISSING)
                self.assertIsNone(rows[1].destination_record_id)
                self.assertEqual(
                    rows[1].decision_for(contexts[7]).status, statuses.UNAVAILABLE
                )
                self.assertEqual(rows[2].issues, (issue.BLANK_IDENTITY,))
                self.assertEqual(
                    rows[2].decision_for(contexts[7]).status, statuses.BLANK
                )
                self.assertEqual(
                    rows[2].decision_for(contexts[9]).status, statuses.UNAVAILABLE
                )
                self.assertEqual(len(rows[2].decisions), 1)
                self.assertEqual(
                    rows[3].issues, (issue.AMBIGUOUS_IDENTITY, issue.UNRESOLVED_CONTEXT)
                )
                self.assertEqual(rows[4].issues, (issue.MIXED_TARGET_AVAILABILITY,))
                self.assertEqual(rows[5].issues, (issue.DUPLICATE_SOURCE_IDENTITY,))
                for row in rows[2:]:
                    self.assertEqual(row.status, result.BLOCKED)
                    self.assertIsNone(row.destination_record_id)
                self.assertNotIn("9123401", repr(rows[0]))
                self.assertNotIn("9000001", repr(rows[0]))
                self.assertNotIn("Fictional confidential description", repr(rows[0]))
                with self.assertRaises(MigrationFoundationError):
                    rows[0].decision_for(content_hash("not-selected"))
                with self.assertRaises(MigrationFoundationError):
                    reconcile.add(logical[0], ())

    def test_conflicting_matches_and_all_collapsing_origins_are_blocked(self):
        for major in (19, 20):
            with self.subTest(major=major):
                model, logical = self._model(
                    major, ((7, 3), (9,), (7, 9), (3, 9), (9,))
                )
                contexts = {
                    item.company_id: item.context_hash for item in model.contexts
                }
                targets = (
                    ((7, 100), (3, 200)),
                    ((9, 100),),
                    ((7, 300), (9, 300)),
                    ((3, 200), (9, 200)),
                    ((9, 200),),
                )
                reconcile = CompanyGroupIdentityReconciler(model)
                for record, checks in zip(logical, targets, strict=True):
                    reconcile.add(
                        record,
                        (
                            self._decision(
                                contexts,
                                company,
                                CompanyContextIdentityStatus.MATCHED,
                                target,
                            )
                            for company, target in checks
                        ),
                    )
                rows = reconcile.finish()
                issue = CompanyLogicalIdentityIssue
                self.assertEqual(
                    rows[0].issues, (issue.CONFLICTING_TARGETS, issue.COLLAPSED_ORIGINS)
                )
                self.assertEqual(rows[1].issues, (issue.COLLAPSED_ORIGINS,))
                self.assertEqual(rows[3].issues, (issue.COLLAPSED_ORIGINS,))
                self.assertEqual(rows[4].issues, (issue.COLLAPSED_ORIGINS,))
                self.assertEqual(rows[2].status, CompanyLogicalIdentityStatus.MATCHED)
                self.assertEqual(rows[2].destination_record_id, 300)
                self.assertEqual(
                    rows[0].decision_for(contexts[7]).destination_record_id, 100
                )
                for row in (rows[0], rows[1], rows[3], rows[4]):
                    self.assertEqual(row.status, CompanyLogicalIdentityStatus.BLOCKED)
                    self.assertIsNone(row.destination_record_id)

    def test_rejects_incomplete_cross_model_or_unobserved_decisions(self):
        model, logical = self._model(19, ((7,), (3, 9)))
        contexts = {item.company_id: item.context_hash for item in model.contexts}
        missing = CompanyContextIdentityStatus.MISSING
        first = self._decision(contexts, 7, missing)
        second = self._decision(contexts, 3, missing)
        third = self._decision(contexts, 9, missing)
        reconcile = CompanyGroupIdentityReconciler(model)
        with self.assertRaises(MigrationFoundationError):
            reconcile.finish()
        for decisions in (
            (),
            (first, first),
            (first, second),
            (self._decision(contexts, 7, CompanyContextIdentityStatus.UNAVAILABLE),),
        ):
            with (
                self.subTest(decisions=decisions),
                self.assertRaises(MigrationFoundationError),
            ):
                reconcile.add(logical[0], decisions)
        with self.assertRaises(MigrationFoundationError):
            reconcile.add(logical[1], (second, third))
        other, other_logical = self._model(19, ((7,), (3, 9)))
        with self.assertRaises(MigrationFoundationError):
            reconcile.add(
                other_logical[0],
                (
                    CompanyContextIdentityDecision(
                        other.contexts[0].context_hash, missing
                    ),
                ),
            )
        reconcile.add(logical[0], (first,))
        with self.assertRaises(MigrationFoundationError):
            reconcile.add_origin(
                replace(logical[1].origin, record_id=logical[0].origin.record_id),
                logical[1].visible_contexts,
                (second, third),
            )
        with self.assertRaises(MigrationFoundationError):
            reconcile.add_origin(
                logical[1].origin, (contexts[9], contexts[3]), (second, third)
            )
        reconcile.add_origin(logical[1].origin, (contexts[3],), (second,))
        with self.assertRaisesRegex(
            MigrationFoundationError, "reconciliation is incomplete"
        ):
            reconcile.finish()

    def test_empty_and_singleton_groups_preserve_coverage_for_both_majors(self):
        for major, selected_ids in product((19, 20), ((9,), (7, 3, 9))):
            with self.subTest(major=major, selected_ids=selected_ids):
                model, _ = self._model(major, (), selected_ids=selected_ids)
                self.assertEqual(CompanyGroupIdentityReconciler(model).finish(), ())
                populated, logical = self._model(
                    major, (selected_ids,), selected_ids=selected_ids
                )
                reconcile = CompanyGroupIdentityReconciler(populated)
                reconcile.add(
                    logical[0],
                    (
                        CompanyContextIdentityDecision(
                            context, CompanyContextIdentityStatus.MISSING
                        )
                        for context in logical[0].visible_contexts
                    ),
                )
                (row,) = reconcile.finish()
                self.assertEqual(row.status, CompanyLogicalIdentityStatus.MISSING)

    def test_shared_match_evidence_translation_never_guesses_a_target(self):
        context_hash = content_hash("fictional-context")
        expected = {
            DestinationIdentityStatus.OMITTED: CompanyContextIdentityStatus.UNRESOLVED,
            DestinationIdentityStatus.SOURCE_BLANK: CompanyContextIdentityStatus.BLANK,
            DestinationIdentityStatus.SOURCE_DUPLICATE: CompanyContextIdentityStatus.SOURCE_DUPLICATE,
            DestinationIdentityStatus.TARGET_MISSING: CompanyContextIdentityStatus.MISSING,
            DestinationIdentityStatus.TARGET_AMBIGUOUS: CompanyContextIdentityStatus.AMBIGUOUS,
            DestinationIdentityStatus.TARGET_UNRESOLVED: CompanyContextIdentityStatus.UNRESOLVED,
            DestinationIdentityStatus.TARGET_UNIQUE: CompanyContextIdentityStatus.MATCHED,
        }
        self.assertEqual(set(expected), set(DestinationIdentityStatus))
        for status, outcome in expected.items():
            with self.subTest(status=status):
                token = (
                    ""
                    if status
                    in (
                        DestinationIdentityStatus.OMITTED,
                        DestinationIdentityStatus.SOURCE_BLANK,
                    )
                    else "private-token"
                )
                target = (
                    9000001
                    if status is DestinationIdentityStatus.TARGET_UNIQUE
                    else None
                )
                evidence = DestinationIdentityRowEvidence(1, status, token, target)
                result = CompanyContextIdentityDecision.from_match(
                    context_hash, evidence
                )
                self.assertEqual(result.status, outcome)
                self.assertEqual(result.destination_record_id, target)
        for status, target in (
            (CompanyContextIdentityStatus.MATCHED, None),
            (CompanyContextIdentityStatus.MATCHED, True),
            (CompanyContextIdentityStatus.MATCHED, 0),
            (CompanyContextIdentityStatus.MISSING, 9000001),
        ):
            with (
                self.subTest(status=status, target=target),
                self.assertRaises(MigrationFoundationError),
            ):
                CompanyContextIdentityDecision(context_hash, status, target)
