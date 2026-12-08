"""Compare exact retained group captures using protected real-store fixtures."""

from __future__ import annotations

import unittest
from dataclasses import asdict, replace
from itertools import product
from unittest.mock import patch

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.odoo_saved_company_data_comparison import (
    CompanySavedChangeCounts,
    CompanySavedContextChanges,
)
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_MANIFEST_KEY,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo_saved_company_data import SavedOdooCompanySetWorkflowError
from impodo.domain.odoo_saved_data_retention import (
    SavedOdooVersionRetiredError,
    SavedOdooVersionUseKind,
)
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.shared.access import LOCAL_ACTOR, AuthorizationError, Capability
from tests.integration.odoo import (
    test_company_capture_acceptance as acceptance_fixtures,
)
from tests.integration.odoo import test_company_saved_capture_retention as fixtures
from tests.support.database_probe import count_duckdb_statements


class SavedCompanyComparisonTests(unittest.TestCase):
    def _accepted(self, major, mode, *, custom=False):
        fixture = fixtures.SavedCompanyCaptureTests()
        self.addCleanup(fixture.doCleanups)
        return fixture._accepted(major, mode, custom=custom)

    @staticmethod
    def _refresh(saved, definition, first, capture_next):
        fresh, frozen, arguments = capture_next()
        updated, second = saved.refresh(
            definition.project_id,
            definition.saved_data_id,
            fresh.workspace_id,
            **fixtures.SavedCompanyCaptureTests._refresh_arguments(
                definition, first, arguments
            ),
        )
        return updated, second, frozen

    def test_shared_logical_and_visible_context_changes_both_majors_modes(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fake, binding, foundation, _, service, arguments, _, capture_next = (
                    self._accepted(major, mode)
                )
                saved = service()
                definition, first = saved.retain(binding.workspace_id, **arguments)
                fake.records = (
                    (
                        101,
                        "Updated shared record",
                        "asset_receivable",
                        True,
                        (3, 7),
                        {3: "400000", 7: "411010", 9: "400000"},
                    ),
                    (102, "Moved record", "expense", True, (7,), {7: "600100"}),
                    fake.records[3],
                    (105, "Added record", "expense", True, (7,), {7: "677000"}),
                )
                updated, second, _ = self._refresh(
                    saved, definition, first, capture_next
                )
                ids = (updated.project_id, updated.saved_data_id)
                calls = tuple(fake.calls)
                if (major, mode) == ("20.0", "LOCAL"):
                    # Historical comparisons after a later reset remain local
                    # and within the exact shared *old* generation, not an
                    # authority to read the newly declared source.
                    acceptance_fixtures.CompanyCaptureAcceptanceTests._declare_reset(
                        foundation, binding
                    )
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    comparison = service().compare_previous(*ids, 2, actor=LOCAL_ACTOR)
                self.assertIsNone(comparison.unavailable)
                self.assertEqual((comparison.previous, comparison.current), (1, 2))
                (model,) = comparison.models
                self.assertEqual(model.model, "account.account")
                self.assertEqual(model.logical, CompanySavedChangeCounts(1, 2, 1, 1))
                self.assertEqual(
                    model.contexts,
                    (
                        CompanySavedContextChanges(
                            1, CompanySavedChangeCounts(0, 1, 1, 0)
                        ),
                        CompanySavedContextChanges(
                            2, CompanySavedChangeCounts(2, 1, 1, 1)
                        ),
                        CompanySavedContextChanges(
                            3, CompanySavedChangeCounts(0, 1, 1, 0)
                        ),
                    ),
                )
                # Shared rows count once, though their visible context changes
                # can legitimately exceed the model's logical total.
                self.assertEqual(model.logical.current_count, second.row_counts[0][1])
                self.assertNotIn("record_id", repr(asdict(comparison)))
                self.assertNotIn("company_id", repr(asdict(comparison)))
                self.assertEqual(tuple(fake.calls), calls)
                self.assertLessEqual(timings.connection_count, 10)
                self.assertLessEqual(timings.schema_check_count, 10)
                # This fixture also releases one adjacent comparison group.
                release_group_checks = sum(
                    "WHERE u.use_id IN" in statement
                    and "h.holder_id IS NOT NULL" in statement
                    for statement in sql
                )
                self.assertEqual(release_group_checks, 1)
                self.assertLessEqual(len(sql) - release_group_checks, 126)
                self.assertEqual(timings.lock_retry_count, 0)
                self.assertEqual(
                    saved.repository.get_latest_company_version(*ids), (updated, second)
                )
                if (major, mode) == ("19.0", "LOCAL"):
                    # A broad-only relationship to an unselected company
                    # changes the logical record without changing any of
                    # the selected singleton observations.
                    record = fake.records[1]
                    fake.records = (
                        fake.records[0],
                        (*record[:4], (7, 99), record[-1]),
                        *fake.records[2:],
                    )
                    self._refresh(saved, updated, second, capture_next)
                    calls = tuple(fake.calls)
                    (model,) = (
                        service().compare_previous(*ids, 3, actor=LOCAL_ACTOR).models
                    )
                    self.assertEqual(
                        model.logical, CompanySavedChangeCounts(0, 1, 0, 3)
                    )
                    self.assertEqual(
                        model.contexts,
                        tuple(
                            CompanySavedContextChanges(
                                ordinal, CompanySavedChangeCounts(0, 0, 0, count)
                            )
                            for ordinal, count in ((1, 1), (2, 4), (3, 1))
                        ),
                    )
                    self.assertEqual(tuple(fake.calls), calls)

    def test_custom_scoped_change_and_empty_model_are_compared_locally(self):
        for major, mode in (("19.0", "LOCAL"), ("20.0", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fake, binding, _, _, service, arguments, _, capture_next = (
                    self._accepted(major, mode, custom=True)
                )
                saved = service()
                definition, first = saved.retain(binding.workspace_id, **arguments)
                # No shared business field changed. Changing a captured blank
                # in one actual observed company must not affect other views.
                fake.rows[(7,)][0]["contextual_value"] = "A new context value"
                for rows in fake.rows.values():
                    for row in rows:
                        row["write_date"] = "2026-10-02 11:00:00"
                updated, second, _ = self._refresh(
                    saved, definition, first, capture_next
                )
                ids = (updated.project_id, updated.saved_data_id)
                calls = tuple(fake.calls)
                (model,) = service().compare_previous(*ids, 2, actor=LOCAL_ACTOR).models
                self.assertEqual(model.model, "x_custom.measure")
                self.assertEqual(model.logical, CompanySavedChangeCounts(0, 1, 0, 0))
                self.assertEqual(
                    model.contexts,
                    (
                        CompanySavedContextChanges(
                            1, CompanySavedChangeCounts(0, 0, 0, 1)
                        ),
                        CompanySavedContextChanges(
                            2, CompanySavedChangeCounts(0, 1, 0, 0)
                        ),
                        CompanySavedContextChanges(
                            3, CompanySavedChangeCounts(0, 0, 0, 1)
                        ),
                    ),
                )
                self.assertEqual(tuple(fake.calls), calls)
                if major == "20.0":
                    for rows in fake.rows.values():
                        rows.clear()
                    self._refresh(saved, updated, second, capture_next)
                    calls = tuple(fake.calls)
                    (model,) = (
                        service().compare_previous(*ids, 3, actor=LOCAL_ACTOR).models
                    )
                    self.assertEqual(
                        model.logical, CompanySavedChangeCounts(0, 0, 1, 0)
                    )
                    self.assertEqual(
                        model.contexts,
                        tuple(
                            CompanySavedContextChanges(
                                ordinal, CompanySavedChangeCounts(0, 0, 1, 0)
                            )
                            for ordinal in (1, 2, 3)
                        ),
                    )
                    self.assertEqual(tuple(fake.calls), calls)

    def test_comparison_database_budget_is_independent_of_shared_row_population(self):
        fake, binding, _, _, service, arguments, _, capture_next = self._accepted(
            "20.0", "REMOTE"
        )
        saved = service()
        definition, first = saved.retain(binding.workspace_id, **arguments)
        # Each of the 300 logical records contributes three independent
        # observed contexts. Verify two full populated versions, not just a
        # large addition to an otherwise empty baseline.
        fake.records = tuple(
            (
                1_000 + number,
                f"Fictional shared record {number}",
                "expense",
                True,
                (3, 7),
                {
                    3: str(600_000 + number),
                    7: str(700_000 + number),
                    9: str(600_000 + number),
                },
            )
            for number in range(300)
        )
        updated, second, _ = self._refresh(saved, definition, first, capture_next)
        row = fake.records[150]
        fake.records = (
            *fake.records[:150],
            (*row[:5], {**row[-1], 7: "780000"}),
            *fake.records[151:],
        )
        self._refresh(saved, updated, second, capture_next)
        calls = tuple(fake.calls)
        with (
            collect_duckdb_request_timings() as timings,
            count_duckdb_statements() as sql,
        ):
            comparison = service().compare_previous(
                updated.project_id, updated.saved_data_id, 3, actor=LOCAL_ACTOR
            )
        self.assertIsNone(comparison.unavailable)
        (model,) = comparison.models
        self.assertEqual(model.logical, CompanySavedChangeCounts(0, 1, 0, 299))
        self.assertEqual(
            model.contexts,
            tuple(
                CompanySavedContextChanges(
                    ordinal, CompanySavedChangeCounts(0, changed, 0, 300 - changed)
                )
                for ordinal, changed in ((1, 0), (2, 1), (3, 0))
            ),
        )
        self.assertEqual(tuple(fake.calls), calls)
        self.assertLessEqual(timings.connection_count, 10)
        self.assertLessEqual(timings.schema_check_count, 10)
        # Unlike versions 1/2, both versions 2/3 have a predecessor to
        # authenticate at claim, initial and final admission. These are the
        # only extra three statements permitted, not one per record/context.
        predecessor_checks = sum(
            "SELECT content_hash FROM saved_odoo_data_version" in statement
            for statement in sql
        )
        self.assertEqual(predecessor_checks, 6)
        # Release verifies the complete adjacent claim group once before its
        # per-version updates. Keep that safety query separate from the
        # population-independent baseline, rather than allowing row growth.
        release_group_checks = sum(
            "WHERE u.use_id IN" in statement
            and "h.holder_id IS NOT NULL" in statement
            for statement in sql
        )
        self.assertEqual(release_group_checks, 1)
        self.assertLessEqual(len(sql) - predecessor_checks - release_group_checks, 123)
        self.assertEqual(timings.lock_retry_count, 0)

    def test_claims_cover_both_verified_scans_release_on_success_and_failure(self):
        fake, binding, foundation, _, service, arguments, artifacts, capture_next = (
            self._accepted("20.0", "LOCAL", custom=True)
        )
        saved = service()
        definition, first = saved.retain(binding.workspace_id, **arguments)
        updated, second, frozen = self._refresh(saved, definition, first, capture_next)
        ids = (updated.project_id, updated.saved_data_id)

        def active_claims():
            with foundation.database.connect(
                foundation.database.registry_path
            ) as connection:
                return connection.execute(
                    """SELECT version_number FROM saved_odoo_version_use
                       WHERE saved_data_id = ? AND released_at IS NULL ORDER BY version_number""",
                    [updated.saved_data_id],
                ).fetchall()

        original_scan = saved.projection.scan

        def observe(*args, **kwargs):
            self.assertEqual(active_claims(), [(1,), (2,)])
            return original_scan(*args, **kwargs)

        for versions, kind in (
            (
                (first, replace(second, source_scope_hash="sha256:" + "0" * 64)),
                SavedOdooVersionUseKind.COMPARISON,
            ),
            ((first, second), SavedOdooVersionUseKind.RESTORE),
        ):
            with self.assertRaises(
                (MigrationConflictError, SavedOdooCompanySetWorkflowError)
            ):
                saved.repository.acquire_version_uses(
                    versions, kind=kind, actor=LOCAL_ACTOR.identity
                )
            self.assertEqual(active_claims(), [])

        calls = tuple(fake.calls)
        with patch.object(saved.projection, "scan", side_effect=observe) as scan:
            comparison = saved.compare_previous(*ids, 2, actor=LOCAL_ACTOR)
            self.assertIsNone(comparison.unavailable)
            self.assertEqual(scan.call_count, 2)
        self.assertEqual(active_claims(), [])
        with patch.object(saved.projection, "scan", wraps=original_scan) as scan:
            unavailable = saved.compare_previous(*ids, 1, actor=LOCAL_ACTOR)
            self.assertIsNotNone(unavailable.unavailable)
            self.assertIsNotNone(
                saved.compare_previous(*ids, 3, actor=LOCAL_ACTOR).unavailable
            )
            with self.assertRaises(AuthorizationError):
                saved.compare_previous(
                    *ids,
                    2,
                    actor=replace(
                        LOCAL_ACTOR, capabilities=frozenset({Capability.PROJECT_VIEW})
                    ),
                )
            scan.assert_not_called()
        self.assertEqual(active_claims(), [])

        original_get = saved.repository.get_company_version

        def retired_previous(project_id, saved_data_id, version_number):
            if version_number == 1:
                raise SavedOdooVersionRetiredError()
            return original_get(project_id, saved_data_id, version_number)

        with (
            patch.object(
                saved.repository, "get_company_version", side_effect=retired_previous
            ),
            patch.object(saved.projection, "scan", wraps=original_scan) as scan,
        ):
            self.assertIsNotNone(
                saved.compare_previous(*ids, 2, actor=LOCAL_ACTOR).unavailable
            )
            scan.assert_not_called()
        self.assertEqual(active_claims(), [])

        def cancelled(*_args, **_kwargs):
            self.assertEqual(active_claims(), [(1,), (2,)])
            raise OdooSourceCaptureCancelled("Fictional cancelled comparison")

        with (
            patch.object(saved.projection, "scan", side_effect=cancelled),
            self.assertRaises(OdooSourceCaptureCancelled),
        ):
            saved.compare_previous(*ids, 2, actor=LOCAL_ACTOR)
        self.assertEqual(active_claims(), [])

        original_admit = saved._admit_version
        admissions = 0

        def changed_after_scans(*args, **kwargs):
            nonlocal admissions
            admissions += 1
            # Two initial admissions succeeded. A conflicting final registry
            # view must withhold the complete candidate and still release.
            if admissions == 3:
                raise MigrationConflictError("Fictional concurrent registry change")
            return original_admit(*args, **kwargs)

        with (
            patch.object(saved, "_admit_version", side_effect=changed_after_scans),
            patch.object(saved.projection, "scan", side_effect=observe) as scan,
        ):
            incomplete = saved.compare_previous(*ids, 2, actor=LOCAL_ACTOR)
            self.assertIsNotNone(incomplete.unavailable)
            self.assertEqual(incomplete.models, ())
            self.assertEqual(scan.call_count, 2)
        self.assertEqual(active_claims(), [])

        def conflicting_generation(workspace_id, **kwargs):
            candidate = observe(workspace_id, **kwargs)
            if workspace_id == second.workspace_id:
                return replace(
                    candidate,
                    receipt=replace(
                        candidate.receipt,
                        acceptance=replace(
                            candidate.receipt.acceptance,
                            generation_hash="sha256:" + "0" * 64,
                        ),
                    ),
                )
            return candidate

        with patch.object(
            saved.projection, "scan", side_effect=conflicting_generation
        ) as scan:
            incomplete = saved.compare_previous(*ids, 2, actor=LOCAL_ACTOR)
            self.assertIsNotNone(incomplete.unavailable)
            self.assertEqual(incomplete.models, ())
            self.assertEqual(scan.call_count, 2)
        self.assertEqual(active_claims(), [])

        dataset = frozen.datasets[0]
        manifest = OdooCompanyCaptureManifest.from_dict(
            dataset.manifest[COMPANY_CAPTURE_MANIFEST_KEY]
        )
        with artifacts.materialize_source_snapshot(
            frozen.data_version_id,
            dataset.snapshot_storage_key,
            expected_sha256=manifest.snapshot_artifact_hash,
        ) as path:
            corrupted = path
        corrupted.write_bytes(b"Fictional damaged current group capture")
        with patch.object(saved.projection, "scan", side_effect=observe) as scan:
            incomplete = saved.compare_previous(*ids, 2, actor=LOCAL_ACTOR)
            self.assertIsNotNone(incomplete.unavailable)
            self.assertEqual(incomplete.models, ())
            self.assertEqual(scan.call_count, 2)
        self.assertEqual(active_claims(), [])
        self.assertEqual(saved.reopen(*ids, 1, actor=LOCAL_ACTOR).version, first)
        self.assertEqual(
            saved.repository.get_latest_company_version(*ids), (updated, second)
        )
        self.assertEqual(tuple(fake.calls), calls)
