"""Exercise exact Product journal and aggregate reconciliation qualification."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime

from impodo.domain.execution.models import (
    ExecutionRowAttempt,
    ExecutionRowStatus,
    ExecutionRun,
    ExecutionRunStatus,
)
from impodo.domain.execution_snapshot import ExecutionRow, ExecutionSnapshot
from impodo.domain.reconciliation import (
    ReconciliationRow,
    ReconciliationRowStatus,
    ReconciliationRun,
    ReconciliationRunStatus,
)
from scripts import qualify_odoo_to_odoo_product as qualification
from tests.application.workspace.execution.test_service import _snapshot

LOAD = {"status": "SUCCEEDED", "verification_complete": True}


def _evidence(
    major: int,
    supporting_models: tuple[str, ...],
) -> tuple[ExecutionSnapshot, ExecutionRun, ReconciliationRun, dict[str, int]]:
    sample = _snapshot()
    product = next(
        row for row in sample.rows if row.target_model == qualification.PRODUCT_MODEL
    )
    reused = tuple(
        replace(
            product,
            row_id=f"support-{index}",
            source_row=index,
            dataset=f"support-{index}",
            target_model=model,
            disposition="UNCHANGED",
            target_match_count=1,
            fields=(),
        )
        for index, model in enumerate(supporting_models, start=1)
    )
    snapshot = replace(
        sample,
        rows=(product, *reused),
        counts={"CREATE": 1, "UPDATE": 0, "UNCHANGED": len(reused)},
        target_odoo_version=f"{major}.0",
    )
    now = datetime.now(UTC)
    journal = ExecutionRowAttempt(
        row_id=product.row_id,
        dataset=product.dataset,
        source_row=product.source_row,
        target_model=product.target_model,
        operation="CREATE",
        field_names=tuple(item.field for item in product.fields),
        proposed_external_id=product.proposed_external_id,
        status=ExecutionRowStatus.COMMITTED,
        odoo_id=81,
    )
    run = ExecutionRun(
        run_id="run",
        workspace_id=snapshot.workspace_id,
        snapshot_hash=snapshot.semantic_hash,
        snapshot_root_hash=snapshot.root_hash,
        preflight_run_id=snapshot.preflight_run_id,
        target_hash=snapshot.target_hash,
        target_database=snapshot.target_database,
        batch_rows=50,
        status=ExecutionRunStatus.COMPLETED,
        started_at=now,
        started_by="qualification",
        completed_at=now,
        rows=(journal,),
    )
    verified = ReconciliationRow(
        row_id=journal.row_id,
        dataset=journal.dataset,
        source_row=journal.source_row,
        target_model=journal.target_model,
        operation=journal.operation,
        execution_status=journal.status.value,
        status=ReconciliationRowStatus.VERIFIED,
        odoo_id=journal.odoo_id,
    )
    reconciliation = ReconciliationRun(
        reconciliation_id="reconciliation",
        workspace_id=run.workspace_id,
        execution_run_id=run.run_id,
        snapshot_hash=run.snapshot_hash,
        target_hash=run.target_hash,
        target_database=run.target_database,
        status=ReconciliationRunStatus.VERIFIED,
        verified_at=now,
        verified_by="qualification",
        unchanged_count=len(reused),
        rows=(verified,),
    )
    expected = {
        model: supporting_models.count(model) for model in qualification.SUPPORT_MODELS
    }
    if major == 20:
        expected["res.company"] = 0
    return snapshot, run, reconciliation, expected


class ProductQualificationVerificationTests(unittest.TestCase):
    def test_aggregate_counts_include_unchanged_reuse_not_extra_writes(self):
        for major in (19, 20):
            for supporting in (
                (),
                ("product.category",),
                ("product.category", "uom.uom"),
                ("product.category", "product.category", "uom.uom"),
            ):
                with self.subTest(major=major, support_count=len(supporting)):
                    snapshot, run, report, expected = _evidence(major, supporting)
                    self.assertEqual(report.verified_count, 1 + len(supporting))
                    self.assertEqual(report.verified_write_count, 1)
                    self.assertEqual(
                        qualification._require_verified_product_load(
                            snapshot,
                            run,
                            report,
                            LOAD,
                            expected,
                        ),
                        81,
                    )

    def test_reject_partial_stale_and_inconsistent_outcomes(self):
        snapshot, run, report, expected = _evidence(20, qualification.SUPPORT_MODELS)
        verified = report.rows[0]
        for wrong_run, wrong_report, response in (
            (None, report, LOAD),
            (run, None, LOAD),
            (replace(run, status=ExecutionRunStatus.OUTCOME_UNKNOWN), report, LOAD),
            (replace(run, rows=()), report, LOAD),
            (replace(run, rows=(run.rows[0], run.rows[0])), report, LOAD),
            (replace(run, snapshot_hash="stale"), report, LOAD),
            (replace(run, snapshot_root_hash="stale"), report, LOAD),
            (replace(run, target_hash="stale"), report, LOAD),
            (run, replace(report, execution_run_id="stale"), LOAD),
            (run, replace(report, snapshot_hash="stale"), LOAD),
            (run, replace(report, unchanged_count=0), LOAD),
            (run, replace(report, rows=()), LOAD),
            (run, replace(report, rows=(verified, verified)), LOAD),
            (run, replace(report, status=ReconciliationRunStatus.FALLOUT), LOAD),
            (
                run,
                replace(
                    report,
                    rows=(replace(verified, status=ReconciliationRowStatus.DIFFERENT),),
                ),
                LOAD,
            ),
            (
                run,
                replace(
                    report,
                    rows=(
                        replace(
                            verified, status=ReconciliationRowStatus.OUTCOME_UNKNOWN
                        ),
                    ),
                ),
                LOAD,
            ),
            (run, replace(report, readback_scope="RECOVERY_TARGETED"), LOAD),
            (run, report, {"status": "FAILED", "verification_complete": True}),
            (run, report, {"status": "SUCCEEDED", "verification_complete": False}),
            (run, report, {**LOAD, "failure_message": "failed"}),
        ):
            with (
                self.subTest(run=wrong_run, report=wrong_report),
                self.assertRaises(qualification.QualificationError),
            ):
                qualification._require_verified_product_load(
                    snapshot,
                    wrong_run,
                    wrong_report,
                    response,
                    expected,
                )

    def test_reject_wrong_journal_verified_identity_and_supporting_disposition(self):
        snapshot, run, report, expected = _evidence(20, qualification.SUPPORT_MODELS)
        journal, verified = run.rows[0], report.rows[0]
        wrong_journal = (
            replace(journal, target_model="uom.uom"),
            replace(journal, row_id="wrong"),
            replace(journal, source_row=journal.source_row + 1),
            replace(journal, odoo_id=None),
            replace(journal, odoo_id=0),
            replace(journal, odoo_id=90),
        )
        wrong_verified = (
            replace(verified, target_model="product.category"),
            replace(verified, row_id="wrong"),
            replace(verified, dataset="wrong"),
            replace(verified, odoo_id=90),
            replace(verified, operation="UPDATE"),
            replace(verified, execution_status="IN_FLIGHT"),
            replace(verified, differing_fields=("name",)),
        )
        for changed in wrong_journal:
            with self.assertRaises(qualification.QualificationError):
                qualification._require_verified_product_load(
                    snapshot,
                    replace(run, rows=(changed,)),
                    report,
                    LOAD,
                    expected,
                )
        for changed in wrong_verified:
            with self.assertRaises(qualification.QualificationError):
                qualification._require_verified_product_load(
                    snapshot,
                    run,
                    replace(report, rows=(changed,)),
                    LOAD,
                    expected,
                )
        self.assertRaises(
            qualification.QualificationError,
            qualification._require_supporting_reuse,
            snapshot,
            {"uom.uom": 2},
        )
        wrong: ExecutionRow = replace(snapshot.rows[-1], disposition="BLOCKED")
        with self.assertRaises(qualification.QualificationError):
            qualification._require_supporting_reuse(
                replace(snapshot, rows=(*snapshot.rows[:-1], wrong)),
                expected,
            )
