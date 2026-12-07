from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from impodo.adapters.artifacts.local_store import LocalArtifactStore
from impodo.application.preflight_service import (
    DEFERRED_SCOPE_DECISION_NAME,
    DEFERRED_SCOPE_PREVIEW_NAME,
    EXECUTION_SNAPSHOT_NAME,
    MANIFEST_NAME,
    REDUCED_EXECUTION_SNAPSHOT_NAME,
    DeferredScopeReview,
    PreflightService,
    _validate_snapshot_projection,
)
from impodo.application.workspace.execution.navigation import (
    ExecutionPreviewSummary,
    ExecutionReviewProjection,
    ExecutionReviewSnapshot,
)
from impodo.application.workspace.execution.review_models import (
    ExecutionReviewBlockerSummary,
    ExecutionReviewDependencySummary,
)
from impodo.domain.errors import ReadinessError
from impodo.domain.mapping.contracts import RowInclusionMode, RowInclusionPolicy
from impodo.domain.odoo.contracts import (
    MetadataRequest,
    MetadataSnapshot,
    RecordRequest,
    RecordSnapshot,
    bind_snapshot_hashes,
    record_snapshot_from_json,
    record_snapshot_json,
    record_snapshot_payload,
)
from impodo.domain.preflight.deferred_scope import (
    DeferredIssue,
    DeferredIssueGroup,
    DeferredIssueScope,
    DeferredOmittedRow,
    DeferredScopeEvidenceError,
    DeferredScopePreview,
)
from impodo.domain.preflight.frozen_input import (
    ReviewWorkbookOmittedRow,
    _workbook_omitted_rows,
)
from impodo.domain.preflight.reports import ReadinessReport
from impodo.domain.preparation.quality import QualityDisposition
from impodo.domain.preparation.staging_contracts import StagingDisposition
from impodo.domain.shared.access import (
    Actor,
    ActorIdentity,
    Capability,
    CapabilityAuthorizationPolicy,
)
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    PreflightResult,
    PreparedRecord,
    TargetFingerprint,
    TargetRecord,
    canonical_json_text,
    target_identity_hash,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import DataClassification, OdooConnectionMode, SourceMode


class PreflightPublicationTests(unittest.TestCase):
    def test_bulk_preview_includes_every_row_issue_and_keeps_run_blockers(self) -> None:
        workspace_id = str(uuid4())
        run_id = str(uuid4())
        rows = tuple(
            SimpleNamespace(
                row_id="sha256:" + str(index) * 64,
                dataset="bom_lines",
                source_row=index,
                source_trace_id=f"trace-{index}",
                source_identity=(index,),
                target_model="mrp.bom.line",
                disposition=disposition,
            )
            for index, disposition in enumerate(("BLOCKED", "BLOCKED", "CREATE"), start=1)
        )
        issues = (
            DeferredIssue("sha256:" + "4" * 64, "REFERENCE_NOT_FOUND", DeferredIssueScope.ROW, rows[0].row_id),
            DeferredIssue("sha256:" + "5" * 64, "REFERENCE_NOT_FOUND", DeferredIssueScope.ROW, rows[1].row_id),
            DeferredIssue("sha256:" + "6" * 64, "RUN_BLOCKER", DeferredIssueScope.RUN),
        )
        service = PreflightService(
            staging=MagicMock(),
            quality=MagicMock(),
            normalization=MagicMock(),
            mappings=MagicMock(),
            workspaces=MagicMock(),
            sources=MagicMock(),
            preflight=MagicMock(),
            artifacts=MagicMock(),
            authorization=CapabilityAuthorizationPolicy(),
        )
        service.current_report = MagicMock(return_value=SimpleNamespace(
            run_id=run_id, result_hash="sha256:" + "7" * 64,
        ))
        service._full_execution_snapshot = MagicMock(return_value=SimpleNamespace(
            rows=rows, semantic_hash="sha256:" + "8" * 64,
        ))
        service._verified_manifest = MagicMock(return_value=({}, b""))
        service._deferred_scope_acceptance = MagicMock(return_value=None)
        service._deferred_issues = MagicMock(return_value=issues)
        service._load_frozen_input = MagicMock(return_value=SimpleNamespace(
            prepared=SimpleNamespace(records=()),
            quality=SimpleNamespace(quarantined_count=0, excluded_count=0),
        ))
        with (
            patch("impodo.application.preflight_service.portable_reference_resolutions", return_value=()),
            patch("impodo.application.preflight_service.prepared_dependency_facts", return_value=()),
        ):
            review = service.deferred_scope_review(workspace_id, selected_issue_ids=None)
            self.assertTrue(review.bulk_preview)
            self.assertEqual(review.preview.selected_issue_ids, tuple(item.issue_id for item in issues[:2]))
            self.assertEqual(review.preview.newly_set_aside_count, 2)
            self.assertEqual(review.preview.remaining_write_count, 1)
            self.assertEqual(review.preview.remaining_run_issue_count, 1)
            self.assertFalse(review.preview.ready_with_records_set_aside)

            service._deferred_issues.return_value = issues[:2]
            review = service.deferred_scope_review(workspace_id, selected_issue_ids=None)
            self.assertTrue(review.preview.ready_with_records_set_aside)

    def test_accepting_deferred_scope_publishes_local_reduced_evidence(self) -> None:
        workspace_id = str(uuid4())
        run_id = str(uuid4())
        issue_id = "sha256:" + "1" * 64
        row_id = "sha256:" + "2" * 64
        full_hash = "sha256:" + "3" * 64
        reduced_hash = "sha256:" + "4" * 64
        preview = DeferredScopePreview(
            comparison_id=run_id,
            comparison_hash="sha256:" + "5" * 64,
            execution_snapshot_hash=full_hash,
            selected_issue_ids=(issue_id,),
            groups=(
                DeferredIssueGroup(
                    group_id="sha256:" + "6" * 64,
                    issue_id=issue_id,
                    root_row_id=row_id,
                    row_ids=(row_id,),
                    counts_by_dataset=(("contacts", 1),),
                    write_count=0,
                ),
            ),
            omitted_rows=(
                DeferredOmittedRow(
                    row_id=row_id,
                    dataset="contacts",
                    source_row=2,
                    source_trace_id="trace-1",
                    disposition="BLOCKED",
                    direct_issue_ids=(issue_id,),
                    inherited_issue_ids=(),
                ),
            ),
            counts_by_dataset=(("contacts", 1),),
            prepared_record_count=3,
            already_set_aside_count=0,
            original_write_count=2,
            omitted_write_count=0,
            remaining_write_count=2,
            remaining_problem_record_count=0,
            remaining_run_issue_count=0,
        )
        issue = DeferredIssue(
            issue_id=issue_id,
            code="REFERENCE_NOT_FOUND",
            scope=DeferredIssueScope.ROW,
            row_id=row_id,
        )
        review = DeferredScopeReview(
            comparison_id=run_id,
            comparison_hash=preview.comparison_hash,
            issues=(issue,),
            candidates=(),
            preview=preview,
        )
        repositories = [MagicMock() for _ in range(7)]
        artifacts = MagicMock()
        service = PreflightService(
            staging=repositories[0],
            quality=repositories[1],
            normalization=repositories[2],
            mappings=repositories[3],
            workspaces=repositories[4],
            sources=repositories[5],
            preflight=repositories[6],
            artifacts=artifacts,
            authorization=CapabilityAuthorizationPolicy(),
        )
        full = SimpleNamespace(semantic_hash=full_hash)
        service._read_deferred_scope = MagicMock(return_value=SimpleNamespace(
            review=review, full_snapshot=full, acceptance=None,
        ))
        service.current_report = MagicMock(
            return_value=SimpleNamespace(run_id=run_id)
        )
        reduced = SimpleNamespace(
            semantic_hash=reduced_hash,
            to_json=lambda: '{"reduced":true}',
            target_odoo_version="19.0",
            relationship_plan=SimpleNamespace(blockers=()),
        )
        execution_summary = ExecutionPreviewSummary(
            preflight_run_id=run_id,
            snapshot_hash=reduced_hash,
            snapshot_root_hash="sha256:" + "7" * 64,
            comparison_status="BLOCKED",
            create_count=1,
            update_count=1,
            unchanged_count=0,
            blocked_count=0,
            ambiguous_count=0,
            relationship_blocker_count=0,
            target_hash="sha256:" + "8" * 64,
            target_odoo_version="19.0",
            read_credential_binding_hash="",
            read_principal_hash="",
            read_permission_hash="",
            read_context_hash="",
            execution_shape_ready=True,
        )
        actor = Actor(
            identity=ActorIdentity("test", "manager", "Data manager"),
            capabilities=frozenset({Capability.PREFLIGHT_RUN}),
        )
        execution_review = ExecutionReviewProjection(
            summary=execution_summary,
            snapshot=ExecutionReviewSnapshot(
                preflight_run_id=run_id,
                semantic_hash=execution_summary.snapshot_hash,
                root_hash=execution_summary.snapshot_root_hash,
                target_hash=execution_summary.target_hash,
                target_database="odoo19_test",
                target_odoo_version="19.0",
                counts={
                    "CREATE": 1,
                    "UPDATE": 1,
                    "UNCHANGED": 0,
                    "BLOCKED": 0,
                    "AMBIGUOUS": 0,
                },
            ),
            datasets=(),
            dependency_summary=ExecutionReviewDependencySummary(),
            blocker_summary=ExecutionReviewBlockerSummary(),
            deferred_create_count=0,
        )

        with (
            patch("impodo.application.preflight_service.observe_business_writes"),
            patch(
                "impodo.application.preflight_service.reduce_execution_snapshot",
                return_value=reduced,
            ) as reducer,
            patch(
                "impodo.application.preflight_service.build_execution_preview_summary",
                return_value=execution_summary,
            ),
            patch(
                "impodo.application.preflight_service.build_execution_review_projection",
                return_value=execution_review,
            ),
        ):
            with self.assertRaisesRegex(DeferredScopeEvidenceError, "preview changed"):
                service.accept_deferred_scope(
                    workspace_id,
                    selected_issue_ids=None,
                    actor=actor,
                    expected_comparison_id=run_id,
                    expected_preview_hash="sha256:" + "f" * 64,
                )
            artifacts.write_report.assert_not_called()
            reducer.assert_not_called()
            acceptance = service.accept_deferred_scope(
                workspace_id,
                selected_issue_ids=None,
                actor=actor,
                expected_comparison_id=run_id,
                expected_preview_hash=preview.semantic_hash,
            )

        self.assertEqual(acceptance.snapshot, reduced)
        reducer.assert_called_once_with(full, preview)
        self.assertEqual(
            {call.args[2] for call in artifacts.write_report.call_args_list},
            {
                DEFERRED_SCOPE_PREVIEW_NAME,
                REDUCED_EXECUTION_SNAPSHOT_NAME,
                DEFERRED_SCOPE_DECISION_NAME,
            },
        )
        repositories[6].save_deferred_scope_projection.assert_called_once()
        saved = repositories[6].save_deferred_scope_projection.call_args
        self.assertEqual(saved.args[:2], (workspace_id, run_id))
        self.assertEqual(saved.kwargs["execution_summary"].comparison_status, "READY")
        self.assertTrue(saved.kwargs["decision_hash"].startswith("sha256:"))

    def test_failed_repository_save_deletes_unpublished_manifest(self) -> None:
        workspace_id = str(uuid4())
        migration_project_id = str(uuid4())
        run_id = str(uuid4())
        target_hash = target_identity_hash(
            connection_mode="LOCAL",
            base_url="http://127.0.0.1:8069",
            database="odoo19_test",
        )
        fingerprint = TargetFingerprint(
            target_hash=target_hash,
            connection_mode="LOCAL",
            database="odoo19_test",
            odoo_version="19.0",
            snapshot_timestamp="2026-08-05T12:00:00Z",
        )
        metadata, records = bind_snapshot_hashes(
            MetadataSnapshot(fingerprint=fingerprint, models={}),
            RecordSnapshot(
                fingerprint=fingerprint,
                records={},
                requested_fields={},
            ),
        )
        result = PreflightResult(
            profile_id="browser_mapping",
            source_hashes={},
            fingerprint=fingerprint,
            metadata_snapshot_hash=metadata.content_hash,
            record_snapshot_hash=records.content_hash,
            decisions=(),
            reference_resolutions=(),
            issues=(),
        )
        report = ReadinessReport(
            run_id=run_id,
            workspace_id=workspace_id,
            mapping_id=str(uuid4()),
            mapping_version=1,
            mapping_content_hash="sha256:" + "1" * 64,
            staging_run_id=str(uuid4()),
            staging_content_hash="sha256:" + "2" * 64,
            quality_run_id=str(uuid4()),
            quality_content_hash="sha256:" + "3" * 64,
            normalization_run_id=str(uuid4()),
            normalization_content_hash="sha256:" + "4" * 64,
            normalization_lifecycle_version=1,
            eligible_dataset_hash="sha256:" + "5" * 64,
            frozen_input_hash="sha256:" + "6" * 64,
            requirement_plan_hash="sha256:" + "7" * 64,
            metadata_snapshot_hash=str(metadata.content_hash),
            record_snapshot_hash=str(records.content_hash),
            result_hash=result.semantic_hash,
            manifest_hash="",
            target_hash=target_hash,
            target_database="odoo19_test",
            target_odoo_version="19.0",
            target_snapshot_at="2026-08-05T12:00:00Z",
            target_module_versions={},
            checked_at=datetime.now(UTC),
            checked_by="Test operator",
            datasets=(),
            rows=(),
        )
        repositories = [MagicMock() for _ in range(7)]
        repositories[4].get.return_value = SimpleNamespace(
            project_id=migration_project_id,
            odoo_connection_mode=OdooConnectionMode.LOCAL,
            odoo_base_url="http://127.0.0.1:8069",
            odoo_database="odoo19_test",
        )
        repositories[6].save_readiness_report.side_effect = WorkspaceError(
            "injected persistence failure"
        )
        artifacts = MagicMock()
        service = PreflightService(
            staging=repositories[0],
            quality=repositories[1],
            normalization=repositories[2],
            mappings=repositories[3],
            workspaces=repositories[4],
            sources=repositories[5],
            preflight=repositories[6],
            artifacts=artifacts,
            authorization=CapabilityAuthorizationPolicy(),
        )
        service._load_frozen_input = MagicMock(
            return_value=SimpleNamespace(
                plan=SimpleNamespace(semantic_hash="sha256:" + "8" * 64, datasets=()),
                prepared=SimpleNamespace(records=()),
                captured_schema=SimpleNamespace(odoo_version="19.0"),
                revision=object(),
                dataset_labels={},
                source_field_labels={},
                staging=object(),
                quality=object(),
                normalization=SimpleNamespace(
                    run_id=report.normalization_run_id,
                    content_hash=report.normalization_content_hash,
                    lifecycle_version=1,
                    eligible_dataset_hash=report.eligible_dataset_hash,
                ),
                content_hash=report.frozen_input_hash,
            )
        )
        service.engine.run = MagicMock(return_value=result)
        requirements = SimpleNamespace(
            metadata_requests=(),
            record_requests=(),
            semantic_hash=report.requirement_plan_hash,
            model_count=0,
            chunk_count=0,
            source_record_count=0,
        )
        actor = Actor(
            identity=ActorIdentity("test", "operator", "Test operator"),
            capabilities=frozenset({Capability.PREFLIGHT_RUN}),
        )
        phases = []
        phase_events = []
        local_scope_active = False
        operation_id = str(uuid4())

        def local_operation(function):
            nonlocal local_scope_active

            self.assertFalse(local_scope_active)
            phase_events.append("local:start")
            local_scope_active = True
            try:
                return function()
            finally:
                local_scope_active = False
                phase_events.append("local:end")

        def read_remote(_requirements):
            self.assertFalse(local_scope_active)
            phase_events.append("remote")
            return metadata, records

        with (
            patch(
                "impodo.application.preflight_service.plan_preflight_requirements",
                return_value=requirements,
            ),
            patch(
                "impodo.application.preflight_service._readiness_report",
                return_value=report,
            ),
            patch(
                "impodo.application.preflight_service.build_execution_snapshot",
                return_value=SimpleNamespace(
                    to_json=lambda: "{}",
                    semantic_hash="sha256:" + "9" * 64,
                    root_hash="sha256:" + "a" * 64,
                    preflight_run_id=report.run_id,
                    target_hash=report.target_hash,
                    preflight_result_hash=report.result_hash,
                    counts={},
                    rows=(),
                    datasets=(),
                    relationship_plan=SimpleNamespace(
                        blocker_count=0,
                        blockers=(),
                        components=(),
                        completions=(),
                        completion_count=0,
                        edge_count=0,
                    ),
                    target_odoo_version="19.0",
                    read_credential_binding_hash="",
                    read_principal_hash="",
                    read_permission_hash="",
                    read_context_hash="",
                ),
            ),
            self.assertRaisesRegex(WorkspaceError, "injected persistence failure"),
            patch("impodo.application.preflight_service.observe_business_writes"),
        ):
            service.compare(
                workspace_id,
                reader=read_remote,
                actor=actor,
                progress=phases.append,
                local_operation=local_operation,
                operation_id=operation_id,
            )

        self.assertEqual(artifacts.write_report.call_count, 2)
        self.assertEqual(artifacts.delete_report.call_count, 2)
        self.assertEqual(
            {call.args[2] for call in artifacts.delete_report.call_args_list},
            {MANIFEST_NAME, EXECUTION_SNAPSHOT_NAME},
        )
        manifest_call = next(
            call
            for call in artifacts.write_report.call_args_list
            if call.args[2] == MANIFEST_NAME
        )
        manifest = json.loads(manifest_call.args[3])
        self.assertEqual(
            manifest["preflight_evidence"]["execution_snapshot_hash"],
            "sha256:" + "9" * 64,
        )
        self.assertEqual(
            phases,
            ["VERIFYING", "READING", "COMPARING", "BUILDING", "PUBLISHING"],
        )
        self.assertEqual(
            phase_events,
            ["local:start", "local:end", "remote", "local:start", "local:end"],
        )
        execution_summary = (
            repositories[6]
            .save_readiness_report.call_args.kwargs["execution_summary"]
        )
        saved_report = repositories[6].save_readiness_report.call_args.args[1]
        self.assertEqual(saved_report.operation_id, operation_id)
        self.assertEqual(execution_summary.preflight_run_id, report.run_id)
        self.assertEqual(
            execution_summary.snapshot_hash,
            "sha256:" + "9" * 64,
        )
        self.assertEqual(execution_summary.comparison_status, report.status)

    def test_report_cleanup_removes_empty_unpublished_run_directory(self) -> None:
        workspace_id = str(uuid4())
        run_id = str(uuid4())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifacts = LocalArtifactStore(root)

            artifacts.write_report(workspace_id, run_id, MANIFEST_NAME, b"{}\n")
            run_directory = root / "ws" / workspace_id / "reports" / run_id
            self.assertTrue(run_directory.is_dir())

            artifacts.delete_report(workspace_id, run_id, MANIFEST_NAME)

            self.assertFalse(run_directory.exists())


class ReviewWorkbookEvidenceTests(unittest.TestCase):
    def test_omission_evidence_distinguishes_source_filters_from_data_findings(self) -> None:
        rows = (
            SimpleNamespace(row_id="filtered", disposition=StagingDisposition.EXCLUDED),
            SimpleNamespace(row_id="invalid", disposition=StagingDisposition.CANDIDATE),
        )
        quality = SimpleNamespace(
            issues=(SimpleNamespace(issue_id="issue", message="Sequence must be a whole number."),),
            row_results=(
                SimpleNamespace(
                    row_id="filtered", dataset="bom_lines", source_row=2,
                    record_label="", effective_disposition=QualityDisposition.EXCLUDED, issue_ids=(),
                ),
                SimpleNamespace(
                    row_id="invalid", dataset="bom_lines", source_row=3,
                    record_label="LINE-3", effective_disposition=QualityDisposition.EXCLUDED,
                    issue_ids=("issue",),
                ),
            ),
        )
        revision = SimpleNamespace(definition=SimpleNamespace(datasets=(
            SimpleNamespace(dataset_id="lines", row_inclusion=RowInclusionPolicy(
                mode=RowInclusionMode.MATCHING_ROWS, included_parent_field="bom_id",
            )),
        )))
        selection = SimpleNamespace(datasets=(
            SimpleNamespace(dataset_id="lines", name="bom_lines", columns=()),
        ))
        self.assertEqual(_workbook_omitted_rows(rows, quality, revision, selection), (
            ReviewWorkbookOmittedRow("bom_lines", 2, "", True, "Use only rows whose linked parent is included."),
            ReviewWorkbookOmittedRow("bom_lines", 3, "LINE-3", False, "Sequence must be a whole number."),
        ))

    def _service(self, *, source_mode: SourceMode = SourceMode.FILE):
        repositories = [MagicMock() for _ in range(7)]
        repositories[4].get.return_value = SimpleNamespace(
            source_mode=source_mode, data_classification=DataClassification.INTERNAL
        )
        service = PreflightService(
            staging=repositories[0],
            quality=repositories[1],
            normalization=repositories[2],
            mappings=repositories[3],
            workspaces=repositories[4],
            sources=repositories[5],
            preflight=repositories[6],
            artifacts=MagicMock(),
            authorization=CapabilityAuthorizationPolicy(),
        )
        report = SimpleNamespace(
            run_id=str(uuid4()),
            frozen_input_hash="sha256:" + "a" * 64,
        )
        service.current_report = MagicMock(return_value=report)
        return service, report

    def test_file_source_returns_exact_prepared_values_and_business_labels(
        self,
    ) -> None:
        service, report = self._service()
        record = PreparedRecord(
            dataset="contacts",
            source_row=2,
            target_model="res.partner",
            source_identity=("CUS-001",),
            target_identity=("CUS-001",),
            target_scope=(),
            scalar_values={"name": "Example contact"},
            references={},
            source_trace_id="sha256:" + "b" * 64,
            issues=(),
        )
        schema = SimpleNamespace(
            models=(
                SimpleNamespace(
                    name="res.partner",
                    label="Contact",
                    fields=(SimpleNamespace(name="name", label="Name", required=True),),
                ),
            )
        )
        normalization_hash = "sha256:" + "c" * 64
        group = SimpleNamespace(
            group_id="sha256:" + "d" * 64,
            name="Trim surrounding spaces",
            explanation="Impodo removed spaces around the contact name.",
        )
        effect = SimpleNamespace(
            eligible=True,
            group_id=group.group_id,
            row_id=record.source_trace_id,
            dataset=record.dataset,
            source_row=record.source_row,
            target_field="name",
            before=" Example contact ",
            after="Example contact",
        )
        service.normalization.get_normalization_evaluation.return_value = (
            SimpleNamespace(
                content_hash=normalization_hash,
                groups=(group,),
                effects=(effect,),
            )
        )
        service._load_frozen_input = MagicMock(
            return_value=SimpleNamespace(
                content_hash=report.frozen_input_hash,
                prepared=SimpleNamespace(records=(record,)),
                dataset_labels={"contacts": "Contacts"},
                captured_schema=schema,
                fields_set_aside=None,
                workbook_omitted_rows=(),
                workbook_mapping_rules={},
                workbook_selection=None,
                workbook_physical_selection_hash="",
                workbook_mappings=(),
                workbook_lineage=None,
                workbook_derived_plan=None,
                normalization=SimpleNamespace(
                    run_id="normalization-run",
                    content_hash=normalization_hash,
                ),
            )
        )

        evidence = service.review_workbook_evidence("workspace", report.run_id)

        self.assertEqual(evidence.records, (record,))
        self.assertEqual(evidence.target_model_labels, {"res.partner": "Contact"})
        self.assertEqual(
            evidence.target_field_labels,
            {("res.partner", "name"): "Name"},
        )
        self.assertEqual(
            evidence.target_field_required,
            {("res.partner", "name"): True},
        )
        self.assertEqual(evidence.normalization_content_hash, normalization_hash)
        self.assertEqual(len(evidence.cell_effects), 1)
        self.assertEqual(
            evidence.cell_effects[0].source_trace_id, record.source_trace_id
        )
        self.assertEqual(evidence.cell_effects[0].rule_name, group.name)
        service.normalization.get_normalization_evaluation.assert_called_once_with(
            "workspace",
            "normalization-run",
        )

    def test_odoo_source_keeps_business_values_out_of_portable_workbook(self) -> None:
        service, report = self._service(source_mode=SourceMode.ODOO)
        service._load_frozen_input = MagicMock()

        evidence = service.review_workbook_evidence("workspace", report.run_id)

        self.assertIsNone(evidence)
        service._load_frozen_input.assert_not_called()
        service.normalization.get_normalization_evaluation.assert_not_called()

    def test_changed_frozen_input_fails_closed(self) -> None:
        service, report = self._service()
        service._load_frozen_input = MagicMock(
            return_value=SimpleNamespace(content_hash="sha256:" + "c" * 64)
        )

        with self.assertRaisesRegex(ReadinessError, "no longer match"):
            service.review_workbook_evidence("workspace", report.run_id)

    def test_changed_normalization_feedback_fails_closed(self) -> None:
        service, report = self._service()
        service._load_frozen_input = MagicMock(
            return_value=SimpleNamespace(
                content_hash=report.frozen_input_hash,
                normalization=SimpleNamespace(
                    run_id="normalization-run",
                    content_hash="sha256:" + "d" * 64,
                ),
            )
        )
        service.normalization.get_normalization_evaluation.return_value = (
            SimpleNamespace(
                content_hash="sha256:" + "e" * 64,
                groups=(),
                effects=(),
            )
        )

        with self.assertRaisesRegex(ReadinessError, "feedback no longer matches"):
            service.review_workbook_evidence("workspace", report.run_id)


class SnapshotProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fingerprint = TargetFingerprint(
            target_hash="sha256:" + "9" * 64,
            connection_mode="LOCAL",
            database="odoo19_test",
            odoo_version="19.0",
            snapshot_timestamp="2026-08-06T12:00:00Z",
        )
        self.metadata_requests = (MetadataRequest("res.partner", ("name", "ref")),)
        self.record_requests = (
            RecordRequest(
                "res.partner",
                ("name", "ref"),
                (["ref", "=", "C001"],),
            ),
        )

    def test_missing_planned_metadata_field_fails_closed(self) -> None:
        metadata = MetadataSnapshot(
            fingerprint=self.fingerprint,
            models={
                "res.partner": ModelMetadata(
                    model="res.partner",
                    description="Contact",
                    fields={
                        "ref": FieldMetadata(name="ref", type="char"),
                    },
                )
            },
        )
        records = RecordSnapshot(
            fingerprint=self.fingerprint,
            records={"res.partner": ()},
            requested_fields={"res.partner": ("name", "ref")},
        )

        with self.assertRaisesRegex(
            ReadinessError,
            "snapshot is incomplete",
        ) as raised:
            _validate_snapshot_projection(
                self.metadata_requests,
                self.record_requests,
                metadata,
                records,
            )
        self.assertEqual(
            raised.exception.failure_code,
            "ODOO_RESPONSE_INCOMPLETE",
        )

    def test_unplanned_metadata_field_fails_closed(self) -> None:
        metadata = MetadataSnapshot(
            fingerprint=self.fingerprint,
            models={
                "res.partner": ModelMetadata(
                    model="res.partner",
                    description="Contact",
                    fields={
                        "name": FieldMetadata(name="name", type="char"),
                        "ref": FieldMetadata(name="ref", type="char"),
                        "email": FieldMetadata(name="email", type="char"),
                    },
                )
            },
        )
        records = RecordSnapshot(
            fingerprint=self.fingerprint,
            records={"res.partner": ()},
            requested_fields={"res.partner": ("name", "ref")},
        )

        with self.assertRaisesRegex(ReadinessError, "unplanned fields"):
            _validate_snapshot_projection(
                self.metadata_requests,
                self.record_requests,
                metadata,
                records,
            )

    def test_streamed_protected_snapshot_matches_canonical_payload(self) -> None:
        records = RecordSnapshot(
            fingerprint=self.fingerprint,
            records={
                "res.partner": (
                    TargetRecord(
                        model="res.partner",
                        odoo_id=7,
                        values={"ref": "C001", "name": "Contact"},
                    ),
                )
            },
            requested_fields={"res.partner": ("name", "ref")},
        )

        self.assertEqual(
            record_snapshot_json(records),
            canonical_json_text(record_snapshot_payload(records)),
        )

    def test_protected_record_snapshot_round_trip_restores_exact_hash(self) -> None:
        _metadata, records = bind_snapshot_hashes(
            MetadataSnapshot(fingerprint=self.fingerprint, models={}),
            RecordSnapshot(
                fingerprint=self.fingerprint,
                records={
                    "res.partner": (
                        TargetRecord(
                            model="res.partner",
                            odoo_id=7,
                            values={"ref": "C001", "name": "Contact"},
                        ),
                    )
                },
                requested_fields={"res.partner": ("name", "ref")},
            ),
        )

        restored = record_snapshot_from_json(record_snapshot_json(records))

        self.assertEqual(restored, records)
        self.assertEqual(restored.content_hash, records.content_hash)


if __name__ == "__main__":
    unittest.main()
