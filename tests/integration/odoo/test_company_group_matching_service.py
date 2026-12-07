"""Exercise actual group matching admission, transport and reconciliation together."""

from __future__ import annotations

import unittest
from itertools import product
from unittest.mock import patch

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.application.data_version.company_group_dependency_obligations import (
    CompanyOperationBlockerIssue,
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
from impodo.domain.odoo.company_destination_impact_review import (
    CompanyDestinationDirectStatus,
    CompanyDestinationEffectImpactStatus,
)
from impodo.domain.odoo.company_group_identity import CompanyLogicalIdentityStatus
from impodo.domain.odoo.company_group_review_decisions import (
    CompanyLogicalReviewStatus,
    CompanyReviewEffectAction,
    CompanyReviewKeepChoices,
)
from impodo.domain.odoo.company_group_value_review import CompanyScalarComparisonStatus
from impodo.domain.odoo.contracts import ConnectorError
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.web.composition.company_group_matching import (
    build_company_group_matching_service,
)
from impodo.web.target_credentials import target_read_credential_id
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupMatchingServiceTests(unittest.TestCase):
    def _service(self, fixture, *, mutate=None):
        def transport(url, headers, body, timeout, method):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            result = fixture.transport(url, headers, body, timeout, method)
            if mutate is not None:
                mutate(url)
            return result

        def gateway(workspace, secret, cancellation):
            self.assertEqual(
                workspace.workspace_id, fixture.destination_binding.workspace_id
            )
            return Json2CompanyDestinationMatchingGateway(
                workspace, secret, transport=transport, cancellation=cancellation
            )

        return build_company_group_matching_service(
            access=fixture.access,
            bindings=fixture.bindings,
            destination_workspaces=fixture.state_reader,
            secret_store=fixture.secret_store,
            projection=fixture.projection,
            gateway_factory=gateway,
        )

    @staticmethod
    def _state(fixture):
        return fixture.admission_service.admit(
            fixture.inputs, fixture.mapping, actor=LOCAL_ACTOR
        ).workspace

    def test_actual_shared_matcher_with_current_destination_and_no_source_odoo(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fixture = fixtures.company_destination_fixture(self, version, mode)
                original = self._state(fixture)
                source_calls = tuple(fixture.source_fake.calls)
                fixture.transport.calls.clear()
                source_credential_id = target_read_credential_id(original)
                service = self._service(fixture)
                with (
                    patch.object(
                        fixture.secret_store, "get", wraps=fixture.secret_store.get
                    ) as credentials,
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    result = service.check(
                        actor=LOCAL_ACTOR,
                        inputs=fixture.inputs,
                        mapping=fixture.mapping,
                        choices=fixture.choices,
                    )
                self.assertLessEqual(timings.connection_count, 12)
                self.assertLessEqual(timings.schema_check_count, 12)
                self.assertLessEqual(len(sql), 118)
                self.assertEqual(timings.lock_retry_count, 0)
                self.assertEqual(
                    result.candidate.projection_hash,
                    fixture.inputs.projection.receipt.content_hash,
                )
                self.assertEqual(
                    result.candidate.mapping_hash, fixture.mapping.content_hash
                )
                self.assertEqual(len(result.matches), len(fixture.mapping.contexts))
                self.assertTrue(result.order.ready)
                self.assertEqual(result.review.totals.unchanged, 1)
                self.assertTrue(result.review.decisions_complete)
                self.assertEqual(result.ownership.owner_count, 0)
                self.assertEqual(result.ownership.blockers, ())
                self.assertEqual(
                    result.review.content_hash,
                    build_company_group_review_candidate(
                        result.candidate, result.matches, result.order
                    ).content_hash,
                )
                self.assertEqual(
                    result.order.mapping_hash, result.candidate.mapping_hash
                )
                self.assertEqual(
                    tuple(
                        (row.source_context_hash, row.destination_match_plan_hash)
                        for row in result.order.contexts
                    ),
                    result.candidate.context_plan_hashes,
                )
                with self.assertRaises(MigrationFoundationError):
                    build_company_group_order_candidate(
                        fixture.inputs,
                        fixture.mapping,
                        result.candidate,
                        tuple(reversed(result.matches)),
                    )
                ((_, (logical,)),) = result.candidate.models
                self.assertEqual(logical.status, CompanyLogicalIdentityStatus.MATCHED)
                self.assertEqual(logical.destination_record_id, 501)
                ((_, (review,)),) = result.candidate.review_models
                self.assertEqual(review.identity, logical)
                self.assertEqual(len(review.effects), 3)
                for effect in review.effects:
                    (comparison,) = effect.comparisons
                    self.assertEqual(
                        comparison.status, CompanyScalarComparisonStatus.UNCHANGED
                    )
                self.assertFalse(review.requires_destination_impact_check)
                self.assertFalse(review.membership.destination_membership_complete)
                self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
                self.assertNotIn(
                    source_credential_id,
                    [call.args[0] for call in credentials.call_args_list],
                )
                self.assertEqual(self._state(fixture), original)
                model = fixture.inputs.projection.models[0].manifest.model
                business_calls = [
                    (url, payload)
                    for url, payload, _ in fixture.transport.calls
                    if f"/{model}/" in url
                ]
                self.assertTrue(business_calls)
                # One bounded business-record read per context on this scalar
                # fixture; two field probes (match and closing metadata fence).
                self.assertEqual(
                    sum(url.endswith("/search_read") for url, _ in business_calls),
                    len(fixture.mapping.contexts),
                )
                self.assertEqual(
                    sum(url.endswith("/fields_get") for url, _ in business_calls),
                    2 * len(fixture.mapping.contexts),
                )
                for url, payload in business_calls:
                    self.assertIn(
                        payload["context"]["allowed_company_ids"], [[4], [8], [10]], url
                    )
                for url, _, _ in fixture.transport.calls:
                    self.assertFalse(
                        url.endswith(("/create", "/write", "/unlink", "/load"))
                    )

    def test_extra_shared_value_is_read_by_exact_target_and_requires_impact_review(
        self,
    ):
        for version, mode in (("19.0", "LOCAL"), ("20.0", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fixture = fixtures.company_destination_fixture(
                    self, version, mode, compare_extra=True
                )
                fixture.transport.calls.clear()
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    result = self._service(fixture).check(
                        actor=LOCAL_ACTOR,
                        inputs=fixture.inputs,
                        mapping=fixture.mapping,
                        choices=fixture.choices,
                    )
                self.assertLessEqual(timings.connection_count, 12)
                self.assertLessEqual(timings.schema_check_count, 12)
                self.assertLessEqual(len(sql), 118)
                ((_, (review,)),) = result.candidate.review_models
                self.assertTrue(review.requires_destination_impact_check)
                (shared,) = [
                    effect
                    for effect in review.effects
                    if effect.effect.field_name == "factor"
                ]
                (difference,) = shared.comparisons
                self.assertEqual(
                    difference.status, CompanyScalarComparisonStatus.DIFFERENT
                )
                self.assertEqual(difference.source_value, 1.25)
                self.assertEqual(difference.destination_value, 2.5)
                self.assertEqual(len(difference.source_context_hashes), 3)
                self.assertFalse(shared.inconsistent_destination_value)
                model = fixture.inputs.projection.models[0].manifest.model
                reads = [
                    payload
                    for url, payload, _ in fixture.transport.calls
                    if url.endswith(f"/{model}/search_read")
                ]
                self.assertEqual(len(reads), 6)
                by_id = [
                    read for read in reads if ["id", "in", [501]] in read["domain"]
                ]
                self.assertEqual(len(by_id), 3)
                self.assertTrue(all("factor" in read["fields"] for read in by_id))
                self.assertEqual(
                    sum(
                        url.endswith(f"/{model}/fields_get")
                        for url, _, _ in fixture.transport.calls
                    ),
                    6,
                )

    def test_direct_membership_and_known_outside_scope_do_not_prove_global_impact(self):
        for version, mode in (("19.0", "LOCAL"), ("20.0", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fixture = fixtures.company_destination_fixture(
                    self, version, mode, compare_extra=True, compare_membership=True
                )
                fixture.transport.calls.clear()
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    result = self._service(fixture).check(
                        actor=LOCAL_ACTOR,
                        inputs=fixture.inputs,
                        mapping=fixture.mapping,
                        choices=fixture.choices,
                    )
                self.assertLessEqual(timings.connection_count, 12)
                self.assertLessEqual(timings.schema_check_count, 12)
                self.assertLessEqual(len(sql), 118)
                ((_, (review,)),) = result.candidate.review_models
                self.assertEqual(
                    review.impact.direct.status, CompanyDestinationDirectStatus.PARTIAL
                )
                self.assertEqual(
                    review.impact.direct.observed_selected_company_ids, (4, 8)
                )
                self.assertEqual(
                    review.impact.direct.observed_outside_company_ids, (12,)
                )
                self.assertFalse(review.impact.direct.global_membership_complete)
                (shared,) = [
                    effect
                    for effect in review.impact.effects
                    if effect.field_name == "factor"
                ]
                self.assertEqual(
                    shared.status,
                    CompanyDestinationEffectImpactStatus.SHARED_SCOPE_UNPROVEN,
                )
                self.assertEqual(shared.observed_outside_direct_company_ids, (12,))
                self.assertEqual(shared.potential_outside_hierarchy_company_ids, (12,))
                self.assertTrue(review.has_blocking_issues)
                self.assertEqual(result.review.totals.blocked, 1)
                self.assertFalse(result.review.decisions_complete)
                ((dataset_id, (decision,)),) = result.review.models
                self.assertEqual(decision.status, CompanyLogicalReviewStatus.BLOCKED)
                (blocked,) = [
                    effect
                    for effect in decision.effects
                    if effect.comparison.effect.field_name == "factor"
                ]
                self.assertEqual(blocked.action, CompanyReviewEffectAction.BLOCKED)
                before = tuple(fixture.transport.calls)
                with (
                    collect_duckdb_request_timings() as review_timings,
                    count_duckdb_statements() as review_sql,
                ):
                    kept = build_company_group_review_candidate(
                        result.candidate,
                        result.matches,
                        result.order,
                        choices=(
                            CompanyGroupReviewChoice(
                                dataset_id,
                                1,
                                CompanyReviewKeepChoices(
                                    decision.comparison_hash,
                                    (blocked.effect_key,),
                                    True,
                                ),
                            ),
                        ),
                    )
                self.assertEqual(review_timings.connection_count, 0)
                self.assertEqual(len(review_sql), 0)
                self.assertEqual(tuple(fixture.transport.calls), before)
                self.assertEqual(kept.totals.reuse_only, 1)
                self.assertEqual(kept.totals.unchanged, 0)
                self.assertTrue(kept.decisions_complete)
                self.assertNotEqual(kept.content_hash, result.review.content_hash)
                with self.assertRaises((MigrationFoundationError, ValueError)):
                    build_company_group_review_candidate(
                        result.candidate,
                        result.matches,
                        result.order,
                        choices=(
                            CompanyGroupReviewChoice(
                                dataset_id,
                                1,
                                CompanyReviewKeepChoices(
                                    "sha256:" + "0" * 64, (blocked.effect_key,), True
                                ),
                            ),
                        ),
                    )
                model = fixture.inputs.projection.models[0].manifest.model
                reads = [
                    payload
                    for url, payload, _ in fixture.transport.calls
                    if url.endswith(f"/{model}/search_read")
                ]
                self.assertEqual(len(reads), 6)
                by_id = [
                    read for read in reads if ["id", "in", [501]] in read["domain"]
                ]
                self.assertEqual(len(by_id), 3)
                self.assertTrue(
                    all(
                        "factor" in read["fields"] and "x_members" in read["fields"]
                        for read in by_id
                    )
                )
                self.assertTrue(
                    all(
                        read["context"]["allowed_company_ids"] in ([4], [8], [10])
                        for read in reads
                    )
                )

    def test_one_logical_operation_owner_for_create_or_scoped_update(self):
        for (version, mode), missing in product(
            (("19.0", "LOCAL"), ("20.0", "REMOTE")), (False, True)
        ):
            with self.subTest(version=version, mode=mode, missing=missing):
                fixture = fixtures.company_destination_fixture(
                    self,
                    version,
                    mode,
                    compare_company=True,
                    missing_target=missing,
                )
                fixture.transport.calls.clear()
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    result = self._service(fixture).check(
                        actor=LOCAL_ACTOR,
                        inputs=fixture.inputs,
                        mapping=fixture.mapping,
                        choices=fixture.choices,
                    )
                self.assertLessEqual(timings.connection_count, 12)
                self.assertLessEqual(timings.schema_check_count, 12)
                self.assertLessEqual(len(sql), 118)
                self.assertEqual(result.ownership.owner_count, 1)
                ((_, (owner,)),) = result.ownership.models
                self.assertEqual(
                    owner.status,
                    CompanyLogicalReviewStatus.CREATE_CANDIDATE
                    if missing
                    else CompanyLogicalReviewStatus.UPDATE_CANDIDATE,
                )
                self.assertEqual(owner.destination_record_id, None if missing else 501)
                self.assertEqual(len(owner.source_context_hashes), 3)
                self.assertEqual(len(owner.effects), 6 if missing else 3)
                if not missing:
                    self.assertTrue(
                        all(
                            effect.comparison.effect.field_name == "x_setting"
                            for effect in owner.effects
                        )
                    )
                self.assertIn(
                    CompanyOperationBlockerIssue.DEPENDENCY_COMPILATION_REQUIRED,
                    {blocker.issue for blocker in result.ownership.blockers},
                )
                self.assertEqual(
                    result.ownership.content_hash,
                    build_company_group_operation_ownership(
                        fixture.inputs,
                        fixture.mapping,
                        result.candidate,
                        result.review,
                        result.matches,
                    ).content_hash,
                )
                self.assertFalse(
                    any(
                        url.endswith(("/create", "/write", "/unlink", "/load"))
                        for url, _, _ in fixture.transport.calls
                    )
                )

    def test_access_drift_and_cancellation_never_return_partial_candidate(self):
        fixture = fixtures.company_destination_fixture(self, "20.0", "REMOTE")
        original = self._state(fixture)
        model = fixture.inputs.projection.models[0].manifest.model
        source_calls = tuple(fixture.source_fake.calls)

        def revoke_after_read(url):
            if url.endswith(f"/{model}/search_read"):
                fixture.transport.denied_models.add(model)

        with self.assertRaises(ConnectorError):
            self._service(fixture, mutate=revoke_after_read).check(
                actor=LOCAL_ACTOR,
                inputs=fixture.inputs,
                mapping=fixture.mapping,
                choices=fixture.choices,
            )
        self.assertEqual(self._state(fixture), original)
        fixture.transport.denied_models.clear()
        start = len(fixture.transport.calls)
        with self.assertRaises(OdooSourceCaptureCancelled):
            self._service(fixture).check(
                actor=LOCAL_ACTOR,
                inputs=fixture.inputs,
                mapping=fixture.mapping,
                choices=fixture.choices,
                cancellation=lambda: len(fixture.transport.calls) > start,
            )
        self.assertEqual(self._state(fixture), original)
        self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
