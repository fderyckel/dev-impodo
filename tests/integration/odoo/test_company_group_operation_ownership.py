"""Verify protected logical owners and context-only dependency obligations."""

from __future__ import annotations

import unittest
from dataclasses import replace
from unittest.mock import patch

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_group_dependency_obligations import (
    CompanyOperationBlockerIssue,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyGroupIdentityService,
)
from impodo.application.data_version.company_group_operation_ownership import (
    build_company_group_operation_ownership,
)
from impodo.application.data_version.company_group_order_review import (
    build_company_group_order_candidate,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewChoice,
    build_company_group_review_candidate,
)
from impodo.application.destination_matching_service import DestinationMatchKeyChoice
from impodo.domain.odoo.company_group_review_decisions import (
    CompanyLogicalReviewStatus,
    CompanyReviewKeepChoices,
)
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.relationship_dependencies import DependencySource, DependencyStrength
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import LOCAL_ACTOR
from tests.integration.odoo import (
    test_company_context_relationship_matching as relationship_fixtures,
)
from tests.integration.odoo import (
    test_company_destination_admission as destination_fixtures,
)
from tests.integration.odoo import test_company_group_matching_service as group_fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupOperationOwnershipTests(unittest.TestCase):
    def _actual(self, major, mode, **options):
        fixture = destination_fixtures.company_destination_fixture(
            self, f"{major}.0", mode, **options
        )
        helper = group_fixtures.CompanyGroupMatchingServiceTests()
        result = helper._service(fixture).check(
            actor=LOCAL_ACTOR,
            inputs=fixture.inputs,
            mapping=fixture.mapping,
            choices=fixture.choices,
        )
        return fixture, result

    def _build(self, inputs, mapping, identity, review, matches):
        with (
            collect_duckdb_request_timings() as timings,
            count_duckdb_statements() as sql,
        ):
            result = build_company_group_operation_ownership(
                inputs, mapping, identity, review, matches
            )
        self.assertEqual(timings.connection_count, 0)
        self.assertEqual(timings.schema_check_count, 0)
        self.assertEqual(len(sql), 0)
        return result

    def test_one_create_owner_across_three_contexts_and_no_owner_for_unchanged(self):
        for major, mode in ((19, "LOCAL"), (20, "REMOTE")):
            with self.subTest(major=major, mode=mode):
                unchanged_fixture, unchanged = self._actual(major, mode)
                empty = self._build(
                    unchanged_fixture.inputs,
                    unchanged_fixture.mapping,
                    unchanged.candidate,
                    unchanged.review,
                    unchanged.matches,
                )
                self.assertEqual(empty.owner_count, 0)
                self.assertFalse(empty.blockers)
                fixture, result = self._actual(
                    major,
                    mode,
                    missing_target=True,
                    compare_company=True,
                    compare_membership=True,
                )
                before_calls = tuple(fixture.transport.calls)
                ownership = self._build(
                    fixture.inputs,
                    fixture.mapping,
                    result.candidate,
                    result.review,
                    result.matches,
                )
                self.assertEqual(tuple(fixture.transport.calls), before_calls)
                self.assertEqual(ownership, result.ownership)
                self.assertEqual(ownership.owner_count, 1)
                ((_, (owner,)),) = ownership.models
                self.assertEqual(
                    owner.status, CompanyLogicalReviewStatus.CREATE_CANDIDATE
                )
                self.assertIsNone(owner.destination_record_id)
                self.assertEqual(len(owner.source_context_hashes), 3)
                self.assertEqual(owner.create_membership_ids, (4, 8))
                self.assertEqual(
                    len(owner.effects), len({item.effect_key for item in owner.effects})
                )
                self.assertEqual(ownership.review_hash, result.review.content_hash)
                self.assertIn(
                    CompanyOperationBlockerIssue.DEPENDENCY_COMPILATION_REQUIRED,
                    {item.issue for item in ownership.blockers},
                )
                self.assertEqual(
                    repr(owner), "<CompanyLogicalOperationOwner protected>"
                )
                self.assertEqual(
                    repr(ownership),
                    "<CompanyGroupOperationOwnershipCandidate protected>",
                )

    def test_one_existing_target_owner_with_only_kept_company_effects(self):
        for major, mode in ((19, "REMOTE"), (20, "LOCAL")):
            with self.subTest(major=major, mode=mode):
                fixture, result = self._actual(
                    major,
                    mode,
                    compare_extra=True,
                    compare_company=True,
                    compare_membership=True,
                )
                self.assertEqual(result.ownership.owner_count, 0)
                self.assertIn(
                    CompanyOperationBlockerIssue.LOGICAL_REVIEW_BLOCKED,
                    {item.issue for item in result.ownership.blockers},
                )
                ((dataset, (decision,)),) = result.review.models
                (shared,) = [
                    item
                    for item in decision.effects
                    if item.comparison.effect.field_name == "factor"
                ]
                choices = CompanyReviewKeepChoices(
                    decision.comparison_hash, (shared.effect_key,), keep_membership=True
                )
                chosen = build_company_group_review_candidate(
                    result.candidate,
                    result.matches,
                    result.order,
                    choices=(CompanyGroupReviewChoice(dataset, 1, choices),),
                )
                before_calls = tuple(fixture.transport.calls)
                ownership = self._build(
                    fixture.inputs,
                    fixture.mapping,
                    result.candidate,
                    chosen,
                    result.matches,
                )
                self.assertEqual(tuple(fixture.transport.calls), before_calls)
                self.assertEqual(chosen.models[0][1][0].keep_choices, choices)
                self.assertEqual(ownership.owner_count, 1)
                ((_, (owner,)),) = ownership.models
                self.assertEqual(
                    owner.status, CompanyLogicalReviewStatus.UPDATE_CANDIDATE
                )
                self.assertEqual(owner.destination_record_id, 501)
                self.assertIsNone(owner.create_membership_ids)
                self.assertEqual(len(owner.effects), 3)
                self.assertEqual(
                    {item.comparison.effect.field_name for item in owner.effects},
                    {"x_setting"},
                )
                self.assertEqual(len(owner.source_context_hashes), 3)
                for changed in (
                    replace(chosen, content_hash=content_hash("changed review hash")),
                    replace(chosen, mapping_hash=content_hash("changed mapping")),
                    result.review,
                ):
                    if changed is result.review:
                        continue  # The original blocked review is valid, not a write owner.
                    with self.assertRaises(MigrationFoundationError):
                        build_company_group_operation_ownership(
                            fixture.inputs,
                            fixture.mapping,
                            result.candidate,
                            changed,
                            result.matches,
                        )
                first, *remaining = result.matches
                stale = replace(
                    first,
                    evidence=replace(
                        first.evidence,
                        source_origins_hash=content_hash("unrelated origins"),
                    ),
                )
                with self.assertRaisesRegex(
                    MigrationFoundationError, "context evidence changed"
                ):
                    build_company_group_operation_ownership(
                        fixture.inputs,
                        fixture.mapping,
                        result.candidate,
                        chosen,
                        (stale, *remaining),
                    )
                with self.assertRaises(OdooSourceCaptureCancelled):
                    build_company_group_operation_ownership(
                        fixture.inputs,
                        fixture.mapping,
                        result.candidate,
                        chosen,
                        result.matches,
                        cancellation=lambda: True,
                    )

    def _relationship_inputs(self, major, mode, *, hierarchical):
        helper = relationship_fixtures.CompanyContextRelationshipMatchingTests()
        self.addCleanup(helper.doCleanups)
        original_node_fake = relationship_fixtures._node_fake

        def node_fake(version, mode):
            fake = original_node_fake(version, mode)
            if not hierarchical:
                # Distinct unscoped keys permit a missing-target owner even
                # where its non-identity relation is unavailable in a branch.
                for rows in fake.rows.values():
                    for row in rows:
                        if row["id"] == 203:
                            row["name"] = "Leaf A"
                        elif row["id"] == 204:
                            row["name"] = "Leaf B"
                fake.rows[(9,)] = [row for row in fake.rows[(9,)] if row["id"] != 201]
            return fake

        with patch.object(relationship_fixtures, "_node_fake", side_effect=node_fake):
            binding, projection, inputs, workspace, mapping = helper._prepare(
                major, mode
            )
        node_dataset = next(
            model.manifest.dataset_id
            for model in inputs.projection.models
            if model.manifest.model == relationship_fixtures.NODE
        )
        original_targets = helper._targets

        def targets(*args, **kwargs):
            rows = original_targets(*args, **kwargs)
            rows[relationship_fixtures.NODE] = ()
            return rows

        def choice(dataset_id, key, **kwargs):
            if dataset_id == node_dataset:
                kwargs["destination_handling"] = (
                    "reuse_or_create" if hierarchical else "transfer"
                )
                kwargs["scope_fields"] = ("parent_id",) if hierarchical else ()
            return DestinationMatchKeyChoice(dataset_id, key, **kwargs)

        with (
            patch.object(helper, "_targets", side_effect=targets),
            patch.object(
                relationship_fixtures, "DestinationMatchKeyChoice", side_effect=choice
            ),
        ):
            matches = tuple(
                helper._match(
                    workspace,
                    context,
                    inputs.context_for(context.source.context_hash),
                    major,
                    mode,
                )
                for context in mapping.contexts
            )
        identity = CompanyGroupIdentityService(projection).reconcile(
            binding.workspace_id,
            actor=LOCAL_ACTOR,
            inputs=inputs,
            mapping=mapping,
            matches=matches,
        )
        order = build_company_group_order_candidate(inputs, mapping, identity, matches)
        review = build_company_group_review_candidate(identity, matches, order)
        return inputs, mapping, identity, review, matches, node_dataset

    def test_exact_hierarchy_missing_provider_creates_are_one_logical_owner_and_hard_obligations(
        self,
    ):
        for major, mode in ((19, "LOCAL"), (20, "REMOTE")):
            with self.subTest(major=major, mode=mode):
                inputs, mapping, identity, review, matches, dataset = (
                    self._relationship_inputs(major, mode, hierarchical=True)
                )
                ownership = self._build(inputs, mapping, identity, review, matches)
                owners = {
                    item.origin.record_id: item
                    for item in dict(ownership.models)[dataset]
                }
                self.assertEqual(set(owners), {201, 202, 203, 204})
                requirements = [
                    item
                    for item in ownership.obligations
                    if item.owner_key == owners[203].owner_key
                    and item.source is DependencySource.TARGET_SCOPE
                ]
                self.assertEqual(len(requirements), 3)
                self.assertTrue(
                    all(
                        item.strength is DependencyStrength.HARD
                        for item in requirements
                    )
                )
                self.assertTrue(
                    all(
                        item.provider_create_owner_keys == (owners[201].owner_key,)
                        for item in requirements
                    )
                )
                self.assertTrue(
                    all(not item.deferred_by_context_order for item in requirements)
                )
                self.assertTrue(all(item.origin_available for item in requirements))
                self.assertFalse(hasattr(ownership, "schedule"))

    def test_unobserved_provider_never_uses_broad_origin_and_optional_strength_is_explicit(
        self,
    ):
        for major, mode in ((19, "LOCAL"), (20, "REMOTE")):
            with self.subTest(major=major, mode=mode):
                inputs, mapping, identity, review, matches, dataset = (
                    self._relationship_inputs(major, mode, hierarchical=False)
                )
                ownership = self._build(inputs, mapping, identity, review, matches)
                owners = {
                    item.origin.record_id: item
                    for item in dict(ownership.models)[dataset]
                }
                self.assertEqual(set(owners), {201, 202, 203, 204})
                branch = next(
                    context.source.context_hash
                    for context in mapping.contexts
                    if context.source.company_id == 9
                )
                requirements = [
                    item
                    for item in ownership.obligations
                    if item.owner_key == owners[203].owner_key
                    and item.source is DependencySource.RELATIONSHIP
                ]
                self.assertEqual(len(requirements), 3)
                self.assertTrue(
                    all(
                        item.strength is DependencyStrength.DEFERRABLE
                        for item in requirements
                    )
                )
                missed = next(
                    item for item in requirements if item.source_context_hash == branch
                )
                self.assertTrue(missed.origin_available)
                self.assertEqual(missed.unobserved_member_count, 1)
                self.assertFalse(missed.provider_create_owner_keys)
                self.assertTrue(
                    all(
                        item.provider_create_owner_keys == (owners[201].owner_key,)
                        for item in requirements
                        if item is not missed
                    )
                )
                self.assertTrue(
                    any(
                        item.issue is CompanyOperationBlockerIssue.PROVIDER_NOT_OBSERVED
                        and item.owner_key == owners[203].owner_key
                        and item.source_context_hash == branch
                        for item in ownership.blockers
                    )
                )


if __name__ == "__main__":
    unittest.main()
